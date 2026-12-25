"""One DM for one restart.

A deploy restarts the bot and the web app. Each process told the admins by
itself, so one deploy sent two DMs. Each process now writes one row to
`service_restart_notice` and waits `WAIT_SEC`. The first process that wakes
takes every row that is not announced and sends one line for all of them. The
other process finds no row and sends nothing.

A restart of one process sends one line that names that process.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from . import db

log = logging.getLogger(__name__)

#: How long a process waits for the other process to start. On the host a
#: deploy starts the web app about 20 seconds after the bot.
WAIT_SEC = 45.0

#: The name of each service in the DM, in the order of the line.
SERVICES = {"bot": "the bot", "web": "the web app"}


def line(rows: list[dict]) -> str | None:
    """The DM text for the starts in `rows` (each with `service` and `build`).
    None when there is no row."""
    known = sorted((r for r in rows if r.get("service") in SERVICES),
                   key=lambda r: list(SERVICES).index(r["service"]))
    if not known:
        return None
    builds = {(r.get("build") or "").strip() for r in known}
    one_build = len(builds) == 1 and "" not in builds

    def name(row: dict) -> str:
        build = (row.get("build") or "").strip()
        if one_build or not build:
            return SERVICES[row["service"]]
        return f"{SERVICES[row['service']]} (build `{build}`)"

    names = [name(r) for r in known]
    who = names[0] if len(names) == 1 else " and ".join(names)
    verb = "is" if len(names) == 1 else "are"
    text = f":arrows_counterclockwise: *QueryHub* restarted: {who} {verb} online."
    if one_build:
        text += f" Build `{builds.pop()}`."
    return text


def record(service: str, build: str | None) -> None:
    """Write the start of `service`. A start that is not announced yet is
    written over, so two fast restarts send one line."""
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO service_restart_notice (service, started_at, build, announced_at) "
            "VALUES (%s, NOW(), %s, NULL) "
            "ON CONFLICT (service) DO UPDATE SET "
            "  started_at = NOW(), build = EXCLUDED.build, announced_at = NULL",
            (service, build))


def take() -> list[dict]:
    """Take every start that is not announced. Two processes that call this
    at the same time do not get the same row: the second one waits for the
    row lock and then finds the row announced."""
    with db.transaction() as cur:
        cur.execute(
            "UPDATE service_restart_notice SET announced_at = NOW() "
            " WHERE announced_at IS NULL RETURNING service, build")
        return [dict(r) for r in cur.fetchall()]


def flush(send: Callable[[str], None]) -> None:
    """Send one line for the starts that wait. Never raises."""
    try:
        text = line(take())
        if text:
            send(text)
    except Exception:
        log.exception("restart DM failed")


def announce(service: str, build: str | None, send: Callable[[str], None],
             wait: float = WAIT_SEC) -> None:
    """Write the start of `service` and send the DM after `wait` seconds.
    Does not block the start of the process. Never raises."""
    try:
        record(service, build)
    except Exception:
        log.exception("could not write the restart of %s", service)
        return
    timer = threading.Timer(wait, flush, args=(send,))
    timer.daemon = True
    timer.name = f"restart-dm-{service}"
    timer.start()
