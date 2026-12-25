"""One place that builds a Slack Web API client. Slack is not a dependency.

On 2026-12-23 the host lost its route to Slack. Each Web API call then waited
for the full client timeout, twice (the SDK tries a connection error again). A
web submit sends several Slack messages, so one `POST /api/queries` took 4 to
14 minutes. The bot waited in its start for longer than the systemd watchdog
allows, and systemd killed it 18 times.

The client made here asks one cheap question first: does a TCP connection to
the Slack API host open in `PROBE_TIMEOUT_SEC`? The answer is kept for a short
time and shared by every client in the process. While the answer is no, a call
raises `SlackUnreachable` at once and sends nothing. The callers already treat
a failed Slack call as "the message was not sent" and continue.

The probe is separate from the call timeout on purpose. A result upload needs
the long timeout, and a short one would cut a large file.
"""
from __future__ import annotations

import logging
import os
import socket
import ssl
import threading
import time
import urllib.error
from urllib.parse import urlparse

log = logging.getLogger(__name__)

PROBE_TIMEOUT_SEC = 3.0
# How long one answer is used. A "no" is kept longer: each new probe during an
# outage costs one caller the probe timeout.
UP_TTL_SEC = 15.0
DOWN_TTL_SEC = 30.0

_TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError,
                     socket.timeout, socket.gaierror, ssl.SSLError)


class SlackUnreachable(ConnectionError):
    """Slack did not answer the probe. The call was not sent."""


_lock = threading.Lock()
_state: dict = {"up": None, "until": 0.0}


def _proxied() -> bool:
    """True when the SDK sends its calls through a proxy. A direct probe then
    says nothing about the calls, so it is skipped."""
    return any(os.environ.get(k) for k in
               ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"))


def _probe(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=PROBE_TIMEOUT_SEC).close()
        return True
    except OSError:
        return False


def _set(up: bool, why: str = "") -> None:
    with _lock:
        was = _state["up"]
        _state["up"] = up
        _state["until"] = time.monotonic() + (UP_TTL_SEC if up else DOWN_TTL_SEC)
    if up and was is False:
        log.info("Slack is reachable again")
    elif not up and was is not False:
        log.warning("Slack is not reachable%s. QueryHub continues without it: "
                    "Slack messages are skipped until it answers again.",
                    f" ({why})" if why else "")


def reachable(base_url: str = "https://slack.com/api/") -> bool:
    """True when the Slack API host accepts a connection. The answer is shared
    in the process and kept for `UP_TTL_SEC` or `DOWN_TTL_SEC`."""
    with _lock:
        if _state["up"] is not None and time.monotonic() < _state["until"]:
            return bool(_state["up"])
    if _proxied():
        _set(True)
        return True
    u = urlparse(base_url)
    up = _probe(u.hostname or "slack.com", u.port or 443)
    _set(up, "no connection in %.0f s" % PROBE_TIMEOUT_SEC)
    return up


def reset() -> None:
    """Forget the last answer. For tests."""
    with _lock:
        _state["up"] = None
        _state["until"] = 0.0


def make(token: str | None = None, **kwargs):
    """A Slack `WebClient` that fails fast while Slack is not reachable.

    `kwargs` go to `WebClient` (`timeout`, for example). The class is built
    here so that this module imports without `slack_sdk` (the no-Slack
    profile)."""
    from slack_sdk import WebClient

    class GuardedWebClient(WebClient):
        def api_call(self, api_method, **kw):
            if not reachable(self.base_url):
                raise SlackUnreachable(
                    f"Slack is not reachable: {api_method} was not sent")
            try:
                return super().api_call(api_method, **kw)
            except _TRANSPORT_ERRORS as e:
                _set(False, type(e).__name__)
                raise

    return GuardedWebClient(token=token, **kwargs)
