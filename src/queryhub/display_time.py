"""Timestamps for people: the stored UTC time shown in the display timezone.

The database stores every timestamp in UTC. Every text a person reads (Slack
messages and DMs, the web UI, the MCP texts) shows the time in ONE timezone:
bot_config `web_display_timezone`, an IANA name such as "Europe/Istanbul".
The default is UTC, so a fresh install shows unambiguous times.

One timezone for everyone keeps a shared message (an admin DM that every
admin gets a copy of) the same for every reader.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from . import config as cfg

_TZ_CACHE: dict[str, tzinfo] = {}

# Short labels people use for a zone, by IANA name. Data, not logic: a zone
# missing here gets its letter abbreviation or a "UTC+3" style offset.
ZONE_LABELS: dict[str, str] = {
    "Europe/Istanbul": "TR",
    "Turkey": "TR",
}


def display_tz() -> tzinfo:
    """The display timezone. An unknown name falls back to UTC."""
    name = (cfg.get_setting("web_display_timezone", "UTC") or "UTC").strip() or "UTC"
    tz = _TZ_CACHE.get(name)
    if tz is None:
        try:
            tz = ZoneInfo(name)
        except Exception:
            tz = timezone.utc
        _TZ_CACHE[name] = tz
    return tz


def _aware(value) -> datetime | None:
    """A datetime for `value`. A naive datetime or ISO string is read as UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def to_display(value) -> datetime | None:
    """`value` (a datetime or an ISO string) moved into the display timezone."""
    at = _aware(value)
    return at.astimezone(display_tz()) if at is not None else None


def zone_label(at: datetime) -> str:
    """The short name of the zone of `at`: a ZONE_LABELS entry ("TR" for
    Europe/Istanbul), else the letter abbreviation ("UTC", "CET"), else the
    offset ("UTC+3:30")."""
    key = getattr(at.tzinfo, "key", None)
    if key in ZONE_LABELS:
        return ZONE_LABELS[key]
    name = at.tzname() or ""
    if name.isalpha():
        return name
    off = at.utcoffset() or timedelta(0)
    minutes = int(off.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours}" + (f":{rest:02d}" if rest else "")


def stamp(value, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """`2026-12-06 19:56 TR`: `value` in the display timezone, with the zone.
    `""` for no value."""
    at = to_display(value)
    if at is None:
        return ""
    return f"{at.strftime(fmt)} {zone_label(at)}"


def now_label() -> str:
    """The zone label of the display timezone right now, e.g. "TR"."""
    return zone_label(datetime.now(timezone.utc).astimezone(display_tz()))
