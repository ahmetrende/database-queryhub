"""Slack messages about emergency mode and about the power grant of a Jr DBA,
from `jr_event_outbox` (migrations 240 and 242).

Every super-admin gets each event as a DM. `emergency_notice_channel` names a
channel that gets it too. A run with no approval has one message for each
receiver: the start posts it with the SQL in its thread, and the end writes the
result into the same message. The person gets only the warning before the end. A row stays pending until each receiver has it, so a Slack outage delays a
message and never loses it. The row records who has it already, so a retry does
not send a message twice. Only a crash between the message and the commit can.
"""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from . import admins, db, display_time, emergency, jr_power, local_users
from . import config as cfg

if TYPE_CHECKING:
    from slack_sdk.web import WebClient

log = logging.getLogger(__name__)

_BATCH = 20
_SQL_MAX = 1500
# One receiver that never answers must not hold a row for ever.
_GIVE_UP_HOURS = 24


def super_admins() -> list[str]:
    return [a["slack_user_id"] for a in admins.list_active()
            if admins.is_super_admin(a["slack_user_id"])]


def _time(value) -> str:
    from datetime import datetime
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return display_time.stamp(value)


def text_of(event: dict, request: dict | None = None,
            started: dict | None = None) -> str:
    """The message of one event. `started` is the payload of the `run_started`
    event of the same request, for a `run_finished` event.

    A number goes in with no `#` before it, or in a code span. Slack links
    `#3` in a section to a channel named 3, and shows "Private channel" in
    place of the number to a person who is not in that channel."""
    from .slack_app.notifications import esc
    d = event["payload"] or {}
    who = _person(event["principal_id"])
    n = event["session_id"]
    kind = event["kind"]
    if kind == "power_given":
        return (f":key: *Power grant {d['grant']} given* to {who} by {_person(d.get('by'))}, "
                f"until `{_time(d['ends_at'])}`. Production writes, schema changes and "
                "requests for unmasked data of this account run with no approval. Each "
                f"run sends a notice.\n*Reason:* {esc(d['reason'])}\n"
                "To close it, run `scripts/jr_dba_admin.py power close` on the host.")
    if kind == "power_closed":
        by = ("The time ended." if d["why"] == "ended"
              else f"{_person(d.get('by'))} closed it.")
        return (f":white_check_mark: *Power grant {d['grant']} of {who} is closed.* {by} "
                f"Cancelled before the run: {d['cancelled']}.")
    if kind == "opened":
        return (f":rotating_light: *Emergency session {n} opened* by {who}. Production writes "
                f"and schema changes run with no approval until `{_time(d['ends_at'])}`.\n"
                f"*Reason:* {esc(d['reason'])}\n"
                "To stop it, open Admin > Emergency in QueryHub.")
    if kind == "extended":
        return (f":rotating_light: *Emergency session {n} extended* by {who}, until "
                f"`{_time(d['ends_at'])}`.\n*Reason:* {esc(d['reason'])}")
    if kind == "closed":
        by = {"ended": "The time ended.", "person": f"{who} closed it."}.get(
            d["why"], f"<@{d.get('by')}> closed it.")
        return (f":white_check_mark: *Emergency session {n} of {who} is closed.* {by}\n"
                f"Requests: {d['requests']}. Failed: {d['failed']}. "
                f"Cancelled before the run: {d['cancelled']}.\n"
                f"*Reason it was opened:* {esc(d['reason'])}")
    if kind == "ending":
        tail = (" You can extend it once, in QueryHub." if d.get("can_extend")
                else " It cannot be extended again.")
        return (f":hourglass: Your emergency session {n} ends at `{_time(d['ends_at'])}`."
                f"{tail}")
    if kind == "new_login_role":
        names = ", ".join(f"`{esc(r)}`" for r in d["roles"][:20])
        return (f":warning: *New login role on `{esc(d['target'])}`*, a free server of a "
                f"Jr DBA: {names}. A login role reaches the server without QueryHub. "
                "Check who created it.")
    if kind == "free_server_unsafe":
        return (f":rotating_light: *`{esc(d['target'])}` is not a free server any more.* "
                f"The daily check found: {esc(' '.join(d['reasons'])[:1000])} "
                "A Jr DBA now waits for approval there.")
    if kind in _RUN_KINDS:
        return _run_text(event, request, started)
    return f"Emergency event `{esc(kind)}` of {who}."


_RUN_KINDS = ("run_started", "run_finished")
_HEADS = {"failed": "failed", "cancelled": "was cancelled"}


def _run_text(event: dict, request: dict | None, started: dict | None) -> str:
    """The one message of a run with no approval, as a list. `run_started`
    posts it, and `run_finished` writes it again with the result, in place.
    The SQL is not in it: it goes to the thread as a file (`_send_run`)."""
    from .slack_app.notifications import esc
    req = request or {}
    d = {"target": req.get("target_alias"), "database": req.get("database_name"),
         "tier": req.get("required_tier"), "unmasked": req.get("unmasked"),
         "why": req.get("justification"),
         **{k: v for k, v in (started or {}).items() if k not in ("sent_to", "posted")},
         **(event["payload"] or {})}
    power = d.get("basis") == "power"
    status = d.get("status")
    if event["kind"] == "run_started":
        icon, head, state = (":zap:" if power else ":rotating_light:",
                             "runs with no approval", "running")
    elif status == "completed":
        rows = d.get("rows")
        icon, head = ":white_check_mark:", "executed with no approval"
        state = f"finished. Rows: {rows if rows is not None else 'not counted'}"
    else:
        why = esc((req.get("error_message") or req.get("decision_reason")
                   or "no reason recorded")[:500])
        icon = ":x:"
        if not d.get("started"):
            head, state = "did not run", f"did not run. {why}"
        elif status == "awaiting_dba_manual":
            head, state = "needs a person to run it", f"a person must run it. {why}"
        else:
            head, state = _HEADS.get(str(status), str(status)), f"{status}. {why}"
    many = d.get("statements")
    work = str(d.get("tier") or "?").upper()
    if many:
        work += f", {many} statement{'' if many == 1 else 's'}"
    if power and d.get("unmasked"):
        work += ". *Unmasked data.*"
    lines = [
        f"{icon} *Request `{event['request_id']}` {head}*",
        f"\u2022 *Person:* {_person(event['principal_id'])}",
        f"\u2022 *Server:* `{esc(str(d.get('target') or '?'))}` / "
        f"`{esc(str(d.get('database') or '?'))}`",
        f"\u2022 *Work:* {work}",
        "\u2022 *Allowed by:* " + ("power grant" if power
                                   else f"emergency session `{event['session_id']}`"),
    ]
    if power and d.get("why"):
        lines.append(f"\u2022 *Reason:* {esc(str(d['why'])[:500])}")
    lines += [f"\u2022 *State:* {state}", "\u2022 *SQL:* in the thread of this message"]
    return "\n".join(lines)


def _person(principal_id: str | None) -> str:
    """A Slack mention, or the plain id of an account that has no Slack."""
    from .slack_app.notifications import esc
    if not principal_id:
        return "QueryHub"
    if principal_id[:1] in ("U", "W") and ":" not in principal_id:
        return f"<@{principal_id}>"
    return f"`{esc(principal_id)}`"


def receivers(event: dict) -> list[str]:
    if event["kind"] == "ending":
        return [event["principal_id"]]
    channel = (cfg.get_setting("emergency_notice_channel", "") or "").strip()
    return super_admins() + ([channel] if channel else [])


def _send(client: WebClient, who: str, text: str) -> None:
    from .slack_app import notifications
    if who[:1] in ("C", "G"):       # a channel. A person is U... or W...
        notifications._post(client, channel=who, text=text[:_SQL_MAX],
                            blocks=notifications.split_text_to_sections(text),
                            **notifications.display_overrides())
    else:
        notifications.dm_requester(client, who, text)


def _send_run(client: WebClient, who: str, text: str, request_id: int,
              query: str | None, thread: dict | None) -> dict | None:
    """Post the one message of a run, or write it again in place. Returns where
    the message is: `{"channel", "ts"}`. A new message gets the SQL in its
    thread as a file."""
    from .slack_app import notifications
    blocks = notifications.split_text_to_sections(text)
    if thread:
        notifications._update(client, channel=thread["channel"], ts=thread["ts"],
                              text=text[:_SQL_MAX], blocks=blocks)
        return thread
    channel = who
    if who[:1] not in ("C", "G"):       # a person: the message goes to the DM
        if not local_users.has_slack(who):      # a local account has no DM
            return None
        channel = client.conversations_open(users=who)["channel"]["id"]
    res = notifications._post(client, channel=channel, text=text[:_SQL_MAX], blocks=blocks,
                              **notifications.display_overrides())
    if not res:
        return None
    where = {"channel": res["channel"], "ts": res["ts"]}
    if query:
        try:
            notifications._upload_query_snippet(client, where["channel"], request_id,
                                                query, where["ts"])
        except Exception:  # noqa: BLE001 - the message is out. A retry would post it twice.
            log.exception("the SQL of request %s did not reach the thread", request_id)
    return where


def _deliver_one(client: WebClient) -> bool | None:
    """Send one pending row. None: nothing waits. False: somebody did not get it.

    The row with the fewest tries goes first, so one that always fails cannot
    hold the others."""
    with db.transaction() as cur:
        cur.execute("SELECT id, kind, principal_id, session_id, request_id, payload, attempts, "
                    "       created_at < NOW() - make_interval(hours => %s) AS old "
                    "  FROM jr_event_outbox WHERE sent_at IS NULL "
                    " ORDER BY attempts, id LIMIT 1 FOR UPDATE SKIP LOCKED",
                    (_GIVE_UP_HOURS,))
        event = cur.fetchone()
        if event is None:
            return None
        payload = event["payload"] or {}
        had = list(payload.get("sent_to") or [])
        request = None
        if event["request_id"] is not None:
            cur.execute(
                "SELECT r.query, r.error_message, r.decision_reason, r.database_name, "
                "       r.required_tier, r.justification, r.unmasked, t.alias AS target_alias "
                "  FROM requests r LEFT JOIN target_servers t ON t.id = r.target_server_id "
                " WHERE r.id = %s", (event["request_id"],))
            request = cur.fetchone()
        # A run has one message for each receiver. `run_started` posts it and
        # records where. `run_finished` writes it again in place.
        run = event["kind"] in _RUN_KINDS and event["request_id"] is not None
        started: dict | None = None
        threads: dict = {}
        posted = dict(payload.get("posted") or {})
        if run:
            twin_kind = "run_finished" if event["kind"] == "run_started" else "run_started"
            cur.execute("SELECT payload FROM jr_event_outbox "
                        " WHERE request_id = %s AND kind = %s ORDER BY id DESC LIMIT 1",
                        (event["request_id"], twin_kind))
            twin = (cur.fetchone() or {}).get("payload") or {}
            if event["kind"] == "run_finished":
                started, threads = (twin or None), dict(twin.get("posted") or {})
            else:
                # These have the last message of the request already.
                had += [w for w in twin.get("sent_to") or [] if w not in had]
        error, waiting = None, 0
        try:
            text = text_of(event, request, started)
        except Exception:  # noqa: BLE001 - a plain message is better than none
            log.exception("emergency notice %s has no text", event["id"])
            text = (f":rotating_light: Emergency event `{event['kind']}` of "
                    f"<@{event['principal_id']}>. Read the audit log in QueryHub.")
        for who in receivers(event):
            # A local account has no Slack.
            if who in had or who.startswith("local:"):
                continue
            try:
                if run:
                    where = _send_run(client, who, text, event["request_id"],
                                      (request or {}).get("query"), threads.get(who))
                    if where:
                        posted[who] = where
                else:
                    _send(client, who, text)
                had.append(who)
            except Exception as e:  # noqa: BLE001 - retried on the next tick
                waiting += 1
                error = type(e).__name__
        attempts = event["attempts"] + 1
        done = not waiting or (bool(had) and event["old"])
        cur.execute("UPDATE jr_event_outbox SET attempts = %s, last_error = %s, "
                    "       payload = %s::jsonb, sent_at = CASE WHEN %s THEN NOW() END "
                    " WHERE id = %s",
                    (attempts, error,
                     json.dumps({**payload, "sent_to": had,
                                 **({"posted": posted} if posted else {})}), done,
                     event["id"]))
        return done


def tick(client: WebClient | None) -> None:
    """One round of the poller: the sweep, then the messages. Never raises."""
    try:
        emergency.sweep()
    except Exception:
        log.exception("emergency sweep failed")
    try:
        jr_power.sweep()
    except Exception:
        log.exception("power grant sweep failed")
    if client is None or not cfg.ENV.slack_enabled:
        return      # no Slack in this profile: the page and the audit log show it
    try:
        for _ in range(_BATCH):
            if not _deliver_one(client):
                break
    except Exception:
        log.exception("emergency notices failed")
