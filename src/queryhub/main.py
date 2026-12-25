"""Entry point: starts the Slack Bolt app in Socket Mode."""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from . import (auth_events, db, executor, health_server, lifecycle,
               migration_state, slack_client, targets, watchdog)
from .config import ENV
from .slack_app import handlers, notifications


def _setup_logging() -> None:
    # Shared with the web process so both emit the same shape. LOG_FORMAT=json
    # switches to one JSON object per line for a log pipeline; see
    # logging_setup for why that is an env var and not a bot_config key.
    from .logging_setup import configure
    configure(level=ENV.log_level)


SLACK_CONNECT_RETRY_SEC = 15.0


def _connect(handler, app, first: bool) -> bool:
    """Open the Socket Mode connection once. False when Slack did not answer:
    the caller tries again later. The failure is logged in full only the
    first time, so an outage does not fill the journal."""
    log = logging.getLogger("queryhub")
    try:
        handler.connect()
    except Exception as e:  # noqa: BLE001 -- any failure means "not connected yet"
        if first:
            log.warning("Slack connection failed (%s: %s). The bot runs "
                        "without Slack and tries again every %.0f s.",
                        type(e).__name__, e, SLACK_CONNECT_RETRY_SEC)
        return False
    log.info("⚡️ Bolt app is running!")
    try:
        notifications.dm_all_admins(
            app.client, ":arrows_counterclockwise: *QueryHub bot* restarted "
            "and is back online (Slack).")
    except Exception:
        log.exception("startup admin DM failed")
    return True


def main() -> int:
    _setup_logging()
    log = logging.getLogger("queryhub")
    # Build stamp: record the exact commit this process runs out of,
    # so an operator reading the logs knows which build is live without
    # guessing from the deploy time.
    try:
        from .web import build_info
        _b = build_info.build()
        log.info("Starting QueryHub (build %s sha %s%s)",
                 _b.get("version", "?"), _b.get("sha", "?"),
                 f" image {_b['image']}" if _b.get("image") else "")
    except Exception:
        log.info("Starting QueryHub")

    from . import access
    access.warn_if_access_model_v2()

    # This entrypoint IS the Slack bot. In the vanilla (no-Slack) profile
    # there is nothing for it to do — the web process runs on its own — so
    # fail fast with a clear message instead of crashing deep in Bolt.
    if not ENV.slack_enabled:
        log.error("SLACK_BOT_TOKEN / SLACK_APP_TOKEN are not set — the Slack "
                  "bot cannot start. Run the web process instead (vanilla "
                  "profile), or set the tokens and install '.[slack]'.")
        return 2

    db.init_pool()
    targets.log_tls_posture()
    # Code that runs ahead of its migrations fails on the first query that
    # needs a new table or column. Say so now. It never stops the start.
    migration_state.warn_if_pending()

    # Sweep lease-expired 'executing' rows (orphaned from a dead process — a
    # query can't survive its connection dying) to failed. Lease-gated so a
    # recent 'executing' row still running in the live web process is left
    # alone; the scheduler loop repeats this sweep so orphans are cleaned up
    # without needing a restart.
    orphaned = executor.reconcile_orphaned_executing()
    if orphaned:
        log.info("Reconciled %d orphaned 'executing' request(s) to failed", orphaned)

    # Bolt auto-enables OAuth + a file-based InstallationStore (and then
    # IGNORES our bot token, breaking authorization → users get a spurious
    # "reinstall this app" message) the moment it sees SLACK_CLIENT_ID /
    # SLACK_CLIENT_SECRET in the environment — which the QueryHub Web app
    # sets. This bot is single-workspace Socket Mode and must authorize with
    # the bot token, so strip those vars from THIS process's env before
    # constructing the App. (The web app runs separately and keeps them.)
    for _oauth_var in ("SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET"):
        os.environ.pop(_oauth_var, None)
    # Slack is not a dependency of the start (2026-12-23). `App(token=...)`
    # calls auth.test before it returns. With no route to Slack that call
    # waited longer than the systemd watchdog allows, and systemd killed the
    # bot 18 times in a row. The client from `slack_client` fails fast while
    # Slack is not reachable, and the token check runs here only when Slack
    # answers. Without it the bot still starts: the scheduler, the
    # auth-events thread and the executor run, and the Socket Mode connection
    # opens when Slack is back (the loop at the end of this function).
    app = App(client=slack_client.make(token=ENV.slack_bot_token),
              token_verification_enabled=False)
    if slack_client.reachable():
        try:
            app.client.auth_test()
        except slack_client.SlackUnreachable:
            pass
        except Exception:
            # A bad token is a configuration error: stop, as before.
            log.exception("Slack refused the bot token (auth.test)")
            raise
    else:
        log.warning("Slack is not reachable at the start. The bot starts "
                    "without it and connects when Slack answers.")
    handlers.register(app)

    # Re-submit any request left 'approved' by a hard crash (the in-memory
    # worker queue does not survive an ungraceful stop). The pool is empty at
    # boot, so this cannot double-run; _run re-authorizes and atomically
    # claims each one.
    resubmitted = executor.resubmit_approved_on_boot(app.client)
    if resubmitted:
        log.info("Re-submitted %d orphaned 'approved' request(s)", resubmitted)

    handler = SocketModeHandler(app, ENV.slack_app_token)

    # Scheduler daemon: polls every 60s for status='scheduled' requests
    # whose scheduled_for is due, flips them to 'executing', and submits.
    scheduler_stop = threading.Event()
    scheduler_thread = threading.Thread(
        target=executor.scheduler_loop,
        args=(app.client, scheduler_stop),
        kwargs={"interval_sec": 60},
        name="scheduler",
        daemon=True,
    )
    scheduler_thread.start()
    log.info("Scheduler thread started")

    # Auth-events daemon: drains auth_event_outbox (trigger-captured
    # authorization changes) into Slack DMs. See auth_events.py.
    auth_events_thread = threading.Thread(
        target=auth_events.poll_loop,
        args=(app.client, scheduler_stop),
        name="auth-events",
        daemon=True,
    )
    auth_events_thread.start()
    log.info("Auth-events thread started")

    # Health endpoint for a container platform (QH_HEALTH_PORT). It fails
    # when a worker thread dies, so the platform restarts the process instead
    # of leaving a bot that no longer dispatches scheduled requests. A drain
    # stops the threads on purpose, so it counts as healthy: a probe must not
    # kill a process that waits for its in-flight queries.
    health = None
    health_port = health_server.port_from_env()
    if health_port is not None:
        health = health_server.start(health_port, {
            "scheduler": lambda: (lifecycle.is_draining()
                                  or scheduler_thread.is_alive()),
            "auth_events": lambda: (lifecycle.is_draining()
                                    or auth_events_thread.is_alive()),
        })

    # Freeze watchdog (watchdog.py). The heartbeat thread stops only when the
    # GIL is held, so it detects a frozen process. With WatchdogSec= in the
    # unit, it also pings systemd while the worker threads live. A dead
    # worker thread then stops the pings, and systemd restarts the bot. A
    # drain stops the threads on purpose, so it counts as healthy.
    watchdog.enable_crash_dumps()
    watchdog_stop = threading.Event()
    heartbeat = watchdog.Heartbeat(
        "QueryHub bot",
        healthy=lambda: (lifecycle.is_draining()
                         or (scheduler_thread.is_alive()
                             and auth_events_thread.is_alive())),
        notify_admins=lambda text: notifications.dm_admins_now(app.client,
                                                               text))
    watchdog.start_thread(heartbeat, watchdog_stop)
    if heartbeat.ping_every is not None:
        watchdog.sd_notify("READY=1")
    log.info("freeze watchdog on (stall %.0f s, systemd ping %s)",
             heartbeat.stall_sec, f"every {heartbeat.ping_every:.0f} s"
             if heartbeat.ping_every is not None else "off")

    stop = threading.Event()

    def _shutdown(signum, _frame):  # noqa: ANN001
        # Keep the signal handler tiny — enter drain + wake the main thread.
        # Draining (a bare bool) makes the submit path refuse NEW work at
        # once; in-flight queries are then allowed to finish in the teardown
        # below (executor.shutdown waits on the pool, bounded by systemd
        # TimeoutStopSec). The old version did the whole teardown here while
        # the main thread was blocked in start(), so the process hung; main()
        # now owns teardown and exits cleanly.
        lifecycle.begin_drain()
        log.info("Signal %s received, draining + shutting down...", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # connect() opens the Socket Mode connection WITHOUT blocking, leaving
    # the main thread free to wait on our own stop event. handler.start()
    # would instead block forever on Bolt's internal event, which close()
    # does not break — the root cause of the slow shutdown.
    #
    # The first connect is tried again every SLACK_CONNECT_RETRY_SEC until it
    # works. A failed connect used to end the process, and systemd started
    # it again in a loop. After the first connect the SDK reconnects itself.
    connected = False
    next_try = 0.0
    try:
        while not stop.is_set():
            if not connected and time.monotonic() >= next_try:
                connected = _connect(handler, app, first=next_try == 0.0)
                next_try = time.monotonic() + SLACK_CONNECT_RETRY_SEC
            stop.wait(timeout=1.0)
    finally:
        scheduler_stop.set()
        # No "stopping" DM here — fanning out to every admin would add
        # latency to a plain restart. The startup DM above already tells
        # admins a restart happened (the service came back). Drain is set in
        # the signal handler; here we just finish in-flight + close.
        try:
            handler.close()
        except Exception:
            log.exception("error closing the Socket Mode handler")
        executor.shutdown()   # waits for in-flight queries (bounded by TimeoutStopSec)
        db.close_pool()
        if health is not None:
            health.shutdown()
        watchdog_stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
