"""One daily summary of the schema catalog problems.

The hourly refresh sent one DM for each connection whose catalog stopped, and
one more when it recovered. One network problem that stopped twelve
connections sent twelve DMs, each with a raw driver error.

The refresh now sends at most one summary a day:

  * the connections are in groups by cause, one line for each cause,
  * a line is New, Continuing or Fixed,
  * a day with nothing new and nothing fixed sends nothing.

The state is in `schema_refresh_health` (migrations 124 and 247):
`alerted_at` opens a problem, `recovered_at` closes one that a summary
showed, and `reported_at` says when a summary last showed the row.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from . import config as cfg
from . import db
from . import display_time

#: The hour of the day, in the display timezone, from which a summary can go.
DEFAULT_HOUR = 9

#: How many connection names one line shows before "+N".
NAME_CAP = 10

ENGINE_LABELS = {
    "postgres": "PostgreSQL",
    "mssql": "SQL Server",
    "clickhouse": "ClickHouse",
    "athena": "Athena",
}

#: (texts to look for in the stored error, the short cause). First match wins.
#: The stored error stays in `schema_refresh_health.last_error` and in the
#: log of the refresh job.
CAUSES: list[tuple[tuple[str, ...], str]] = [
    (("no ro credential",), "The connection has no RO credential"),
    (("password authentication failed", "authentication failed",
      "login failed", "28p01"), "The login failed"),
    (("does not exist",), "The database does not exist"),
    (("permission denied", "not enough privileges", "access_denied"),
     "The login has no permission"),
    (("no databases enumerated",), "The server lists no database"),
    (("unreachable", "timeout", "timed out", "refused",
      "could not translate", "network", "connection"),
     "The server does not answer"),
]
OTHER_CAUSE = "Other error"


def cause(error: str | None) -> str:
    """The short cause of one stored refresh error."""
    text = (error or "").lower()
    for needles, label in CAUSES:
        if any(n in text for n in needles):
            return label
    return OTHER_CAUSE


def split(rows: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """(new, continuing, fixed) for the health rows in `rows`.

    New: a problem is open and no summary showed it.
    Continuing: a problem is open and a summary showed it.
    Fixed: the catalog refreshed again and no summary said so.
    """
    new: list[dict] = []
    continuing: list[dict] = []
    fixed: list[dict] = []
    for r in rows:
        opened, shown = r.get("alerted_at"), r.get("reported_at")
        if opened is not None:
            (continuing if shown is not None and shown >= opened else new).append(r)
            continue
        closed = r.get("recovered_at")
        if closed is not None and (shown is None or shown < closed):
            fixed.append(r)
    return new, continuing, fixed


def _names(aliases: list[str]) -> str:
    aliases = sorted(aliases)
    shown = ", ".join(f"`{a}`" for a in aliases[:NAME_CAP])
    return shown + (f" +{len(aliases) - NAME_CAP}" if len(aliases) > NAME_CAP else "")


def _lines(rows: list[dict]) -> list[str]:
    """One bullet for each (cause, engine). The largest group comes first."""
    groups: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        engine = r.get("engine") or "postgres"
        groups.setdefault((cause(r.get("last_error")), engine), []).append(r["alias"])
    out = []
    for (why, engine), aliases in sorted(
            groups.items(), key=lambda g: (-len(g[1]), g[0])):
        count = f" · {len(aliases)} connections" if len(aliases) > 1 else ""
        out.append(f"• *{why}* · {ENGINE_LABELS.get(engine, engine)}{count}: "
                   f"{_names(aliases)}")
    return out


def text(new: list[dict], continuing: list[dict], fixed: list[dict]) -> str | None:
    """The summary DM. None when nothing is new and nothing is fixed: the
    admins already know the problems that continue."""
    if not new and not fixed:
        return None
    icon = ":warning:" if new else ":white_check_mark:"
    lines = [f"{icon} *Schema catalog: daily summary*"]
    if new or continuing:
        lines.append("Browse, search and autocomplete show an old snapshot "
                     "for these connections.")
    if new:
        lines += ["", f"*New ({len(new)})*"] + _lines(new)
    if continuing:
        lines += ["", f"*Continuing ({len(continuing)})*"] + _lines(continuing)
    if fixed:
        lines += ["", f"*Fixed ({len(fixed)}):* {_names([r['alias'] for r in fixed])}"]
    return "\n".join(lines)


def due(now: datetime, last_sent: datetime | None, hour: int) -> bool:
    """True when a summary can go now: the hour has come and no summary went
    today. Both times are in the display timezone."""
    if now.hour < hour:
        return False
    return last_sent is None or last_sent.date() < now.date()


def rows() -> list[dict]:
    """The health rows of the enabled connections that a summary can show."""
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT h.target_server_id, t.alias, t.engine, h.last_error, "
            "       h.alerted_at, h.recovered_at, h.reported_at "
            "  FROM schema_refresh_health h "
            "  JOIN target_servers t ON t.id = h.target_server_id "
            " WHERE t.enabled "
            "   AND (h.alerted_at IS NOT NULL OR h.recovered_at IS NOT NULL) "
            " ORDER BY t.alias")
        return [dict(r) for r in cur.fetchall()]


def last_sent() -> datetime | None:
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT max(reported_at) AS at FROM schema_refresh_health")
        row = cur.fetchone()
    return row["at"] if row else None


def mark(target_ids: list[int]) -> None:
    if not target_ids:
        return
    with db.transaction() as cur:
        cur.execute("UPDATE schema_refresh_health SET reported_at = NOW() "
                    " WHERE target_server_id = ANY(%s)", (list(target_ids),))


def send_if_due(send: Callable[[str], int]) -> bool:
    """Send the summary when it is due and has something to say.

    `send` gets the text and returns how many admins got it. The rows are
    marked as shown only when at least one admin got the DM, so a Slack
    problem makes the next hourly run try again.
    """
    hour = cfg.get_int("schema_catalog_digest_hour", DEFAULT_HOUR)
    now = datetime.now(display_time.display_tz())
    if not due(now, display_time.to_display(last_sent()), hour):
        return False
    new, continuing, fixed = split(rows())
    body = text(new, continuing, fixed)
    if body is None:
        return False
    if send(body) < 1:
        return False
    mark([r["target_server_id"] for r in new + continuing + fixed])
    return True
