"""Request-scoped dependencies: the verify_session middleware (as a
FastAPI dependency so no route can forget it) + the live Slack
employment check used at the dangerous moments."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from starlette.requests import HTTPConnection

from .. import admins, audit, db, requesters
from .. import config as cfg
from . import idp_assertion, sessions
from .. import slack_client

log = logging.getLogger(__name__)

SESSION_COOKIE = "qh_session"
REFRESH_COOKIE = "qh_refresh"
ASSERTION_HEADER = "x-idp-assertion"


def _error(status: int, code: str, message: str,
           **extra) -> HTTPException:
    """API_CONTRACT error envelope.

    `extra` adds structured fields beside code/message for the errors that
    have them — `reasons` on a confirmation-required 409. Keyword-only and
    additive, so every existing call site produces a byte-identical body.
    """
    detail = {"code": code, "message": message}
    detail.update({k: v for k, v in extra.items() if v not in (None, (), [])})
    return HTTPException(status_code=status, detail=detail)


PORTAL_ONLY_MESSAGE = "Refused: QueryHub opens through the portal. Sign in there."


def own_ui_allowed(principal_id: str) -> bool:
    """False when `web_own_ui_super_admin_only` is on and this person is neither
    a super-admin nor on the `web_own_ui_allowed_users` list.

    Judges a browser session only. A portal request carries an assertion and
    never reaches this check. A failed read of a key or of the admin rows
    raises, which refuses the request: this gate closes on a fault, it does
    not open.
    """
    val = (cfg.get_setting("web_own_ui_super_admin_only", "off") or "").strip().lower()
    if val not in {"on", "1", "true", "yes"}:
        return True
    if principal_id and principal_id in _own_ui_allowed_users():
        return True
    return admins.is_super_admin(principal_id)


def _own_ui_allowed_users() -> set[str]:
    """The ids on `web_own_ui_allowed_users`: comma-separated, spaces ignored.
    An empty or unset key is an empty set. The match is exact, so a person
    needs the same id that the session carries."""
    raw = cfg.get_setting("web_own_ui_allowed_users", "") or ""
    return {part.strip() for part in raw.split(",") if part.strip()}


class AssertionRefused(Exception):
    """An identity assertion that this service refused, in the words that the
    caller may see.

    `person` is true for a refusal about the person (no account, outside the
    domain, an address that two people share). Its code and its message say
    what to do. Every other refusal is a seam failure: the code is
    `unauthenticated`, the message is generic, and only the log names the
    cause.
    """

    def __init__(self, code: str, message: str, person: bool):
        super().__init__(message)
        self.code = code
        self.message = message
        self.person = person


def assertion_claims(raw: str, method: str, target: str, body: bytes) -> dict:
    """The session claims of a request that the panel proves with an
    assertion (AUTH.md section 1.2), or AssertionRefused.

    One answer for every route that takes an assertion: the proxied `/api`
    routes (through `current_user`) and the idp door of `/mcp`. Each route
    picks its own status code. The person and the refusal codes come from
    here only.
    """
    try:
        principal = idp_assertion.verify(raw, method, target, body)
    except idp_assertion.AssertionError_ as e:
        log.warning("idp assertion refused: %s", e.code)
        # A refusal about the person names its code, so the panel can tell
        # the person what to do. A seam failure stays generic.
        person = idp_assertion.PERSON_MESSAGES.get(e.code)
        if person is not None:
            raise AssertionRefused(e.code, person, True) from e
        raise AssertionRefused("unauthenticated",
                               "Refused: the identity assertion is not valid.",
                               False) from e
    # No `sid`: a proxied request has no server-side session to revoke. Its
    # bound is the 60-second lifetime plus the panel's own revocation.
    # `name` is carried so the 41 `claims.get("name") or uid` call sites
    # render a person rather than a raw principal id. It comes from the
    # requesters/admins row, not from the token's `name` claim: the panel
    # says who is acting, this service says what it knows about them.
    # `panel_login` is in the claims only when the panel says that the person
    # drives the request in an SSO session (`own_session`).
    return {"sub": principal.id, "name": principal.name,
            "provider": "idp", "sid": None,
            **({"panel_login": "sso"} if principal.own_login else {})}


def current_user(conn: HTTPConnection) -> dict:
    """AUTH.md §3 — runs on every protected route, cheap:
    token extract → signature+exp → revocation lookup. Returns the
    session claims; endpoints do their own per-query grant checks.

    Typed as `HTTPConnection` — the base class of both Request and WebSocket —
    rather than `Request`, and that is a fix rather than a tidy-up. The queries
    router carries `Depends(block_pw_gate)`, which depends on this; FastAPI
    cannot supply a `Request` to a WebSocket route, so every handshake on
    /api/queries/{id}/stream raised
    `TypeError: current_user() missing 1 required positional argument: 'request'`
    and was rejected with a 500. The live-status stream had therefore never
    worked since that router dependency was added — and because the frontend
    falls back to HTTP polling when the socket will not open, the feature
    degraded silently instead of failing visibly.

    Cookies and headers are on HTTPConnection, so nothing else changes.
    """
    # A request carrying an assertion comes from the IDP panel, and is judged
    # ONLY by that assertion. Checked first and exclusively: falling through to
    # the cookie after refusing one would let a stale browser session stand in
    # for a proxy call this service just rejected.
    raw = conn.headers.get(ASSERTION_HEADER)
    if raw:
        if conn.scope.get("type") == "websocket":
            # The panel does not relay sockets; it polls. Refused before
            # verify() runs, so a handshake cannot spend the single-use jti of
            # an assertion, and without falling back to the cookie either.
            log.warning("idp assertion refused: websocket")
            raise _error(401, "unauthenticated",
                         "Refused: websockets do not accept identity assertions.")
        try:
            # No `sid` in these claims, and the early return here is what
            # keeps the liveness lookup below from running for a proxied
            # request (see assertion_claims).
            return assertion_claims(
                raw,
                conn.scope.get("method", "GET"),
                _request_target(conn),
                conn.scope.get("_body", b""),
            )
        except AssertionRefused as e:
            raise _error(401, e.code, e.message) from e

    token = conn.cookies.get(SESSION_COOKIE)
    if not token:
        auth = conn.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        raise _error(401, "unauthenticated", "You have no session. Sign in.")
    claims = sessions.verify_access(token)
    if claims is None:
        raise _error(401, "unauthenticated",
                     "Your session expired or is not valid. Sign in again.")
    check_session_claims(claims)
    return claims


def check_session_claims(claims: dict) -> None:
    """Live session checks shared by `current_user` and the status socket:
    session alive, local account enabled, own UI allowed. Raises the same
    HTTP errors `current_user` always raised."""
    if not sessions.session_alive(claims["sid"], claims.get("sub")):
        raise _error(401, "unauthenticated",
                     "Your session is revoked. Sign in again.")
    # Liveness for local accounts: a disabled local_users row must
    # lock the account out on the very next request, without waiting for the
    # short access token to expire or an explicit session revoke. Slack /
    # requester / admin liveness is covered by require_whitelisted +
    # require_admin (both check the enabled row) on the routes that gate on
    # them; local accounts have no such external check, so enforce it here.
    if claims.get("provider") == "local":
        from .. import local_users
        uname = local_users.username_of(claims.get("sub") or "")
        row = local_users.get(uname) if uname else None
        if row is None or not row.get("enabled", False):
            raise _error(401, "unauthenticated",
                         "Your account is disabled. Ask an admin to enable it.")
    # An access token minted before an operator closed the own UI must stop
    # working at once, not when it expires.
    if not own_ui_allowed(claims.get("sub") or ""):
        raise _error(403, "ui_super_admin_only", PORTAL_ONLY_MESSAGE)


def _request_target(conn: HTTPConnection) -> str:
    """Path plus query string — exactly the target the panel signed. Verifying
    a bare path would accept an assertion minted for a different query."""
    path = conn.scope.get("path", "")
    qs = conn.scope.get("query_string", b"").decode()
    return f"{path}?{qs}" if qs else path


def require_whitelisted(claims: dict) -> None:
    """The same gate /sql applies at entry: an enabled requesters row
    (admins pass implicitly)."""
    uid = claims["sub"]
    if admins.is_admin(uid) or requesters.is_allowed(uid):
        return
    raise _error(403, "forbidden",
                 "Refused: you are not whitelisted for QueryHub. "
                 "Ask the DBA team for access.")


def block_if_password_change_required(claims: dict) -> None:
    """403 if this is a local account flagged must_change_pw. Called before
    the dangerous action (query submit) so a handed-off account can't be used
    until its password is reset. Live single-row lookup; no-op for non-local
    providers."""
    if claims.get("provider") != "local":
        return
    from .. import local_users
    uname = local_users.username_of(claims.get("sub") or "")
    if not uname:
        return
    row = local_users.get(uname)
    if row and row.get("must_change_pw"):
        raise _error(403, "password_change_required",
                     "You must change your password before you run queries.")


def origin_is_same_site(conn: HTTPConnection) -> bool:
    """True when the request's Origin matches its own Host (or there is none).

    Shared by the HTTP security middleware and the WebSocket handshake so the
    two cannot drift. Compared against the request's own Host rather than a
    configured value, so a legitimate same-origin call is never blocked whatever
    hostname the deployment answers on.

    A MISSING Origin passes: browsers always send one on a cross-site request,
    so its absence means a non-browser client — which carries no ambient
    credential, and still has to authenticate.
    """
    origin = conn.headers.get("origin")
    if not origin:
        return True
    from urllib.parse import urlsplit
    o_host = urlsplit(origin).netloc.lower()
    req_host = (conn.headers.get("host") or "").lower()
    if not o_host or not req_host:
        return True
    return o_host == req_host


def _trust_proxy() -> bool:
    val = (cfg.get_setting("web_trusted_proxy", "off") or "").strip().lower()
    return val in {"on", "1", "true", "yes"}


def _trusted_proxy_hops() -> int:
    """How many proxy hops sit in front — i.e. how far from the RIGHT to read."""
    try:
        n = cfg.get_int("web_trusted_proxy_hops", 1)
    except Exception:
        return 1
    return n if 1 <= n <= 10 else 1


def client_ip(request: Request) -> str | None:
    """Best-effort client IP for the login throttle and the audit trail.

    X-Forwarded-For is CLIENT-controlled unless a trusted reverse proxy sets
    it, so honor it only when `web_trusted_proxy` is enabled.
    Otherwise a client could spoof the header to bypass the per-IP login
    throttle or poison the audit trail — default to the real peer address.

    WHICH hop matters as much as whether to read the header, and taking the
    leftmost was wrong. nginx's standard
    `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for` APPENDS the
    real peer to whatever the client sent, so a request carrying
    `X-Forwarded-For: 9.9.9.9` arrives as `9.9.9.9, <real-ip>` — and the
    leftmost entry is the attacker's own string. The throttle then counts per
    attacker-chosen key, which makes the per-IP login limit trivially evadable,
    and the same forged value lands in audit_log.

    The trustworthy end is the RIGHT: every proxy appends, so the last entry was
    written by the hop nearest us. Step back `web_trusted_proxy_hops` entries
    (default 1 = one reverse proxy in front; set 2 for proxy-behind-proxy).
    """
    if _trust_proxy():
        parts = [p.strip() for p in
                 request.headers.get("x-forwarded-for", "").split(",")
                 if p.strip()]
        if parts:
            hops = _trusted_proxy_hops()
            # A chain shorter than the configured hop count means the header
            # does not describe the deployment. Degrade to the leftmost rather
            # than index out of range: a mis-set number should not 500 every
            # request.
            return parts[-hops] if len(parts) >= hops else parts[0]
    return request.client.host if request.client else None


def block_pw_gate(claims: dict = Depends(current_user)) -> None:
    """Router-level guard: a local account flagged must_change_pw is
    blocked from every action route — data, queries, admin, requests — until
    it resets its password. Applied as a router dependency so no route can
    forget it; /me, logout and the change-password endpoint live on the app
    (not these routers) and stay reachable so the reset flow works. FastAPI
    caches current_user within a request, so this does not re-verify."""
    block_if_password_change_required(claims)


# users.info answers that settle it: the account is gone, or this workspace
# cannot see it. `users_not_found` is lookupByEmail's spelling; users.info says
# `user_not_found`, which the old substring test missed. Anything else, such as
# a timeout, a rate limit or a bad bot token, says nothing about the person.
_GONE_ERRORS = frozenset({"user_not_found", "users_not_found", "user_not_visible"})


def slack_employment(principal_id: str) -> str:
    """Ask Slack whether `principal_id` still works here: "active", "gone", or
    "unknown" when Slack could not answer.

    With no Slack workspace configured there is nobody to ask, and the answer
    is "active": the enabled requester or admin row is the whole check. Every
    "active" answer is recorded (`slack_liveness`), so a later "unknown" can be
    judged by how recently Slack last vouched for the person."""
    if not cfg.ENV.slack_enabled:
        return "active"
    try:
        from slack_sdk.errors import SlackApiError
    except ImportError:
        log.error("SLACK_BOT_TOKEN is set but slack_sdk is not installed; "
                  "employment cannot be checked")
        return "unknown"
    try:
        info = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=5).users_info(
            user=principal_id)
    except SlackApiError as e:
        code = (getattr(e, "response", None) or {}).get("error")
        if code in _GONE_ERRORS:
            return "gone"
        log.warning("users.info for %s answered %s", principal_id, code)
        return "unknown"
    except Exception as e:  # noqa: BLE001 -- transport: nothing about the person
        log.warning("users.info transport failure for %s: %s", principal_id,
                    type(e).__name__)
        return "unknown"
    if (info.get("user") or {}).get("deleted"):
        return "gone"
    try:
        db.execute(
            "INSERT INTO slack_liveness (principal_id, active_at) VALUES (%s, NOW()) "
            "ON CONFLICT (principal_id) DO UPDATE SET active_at = EXCLUDED.active_at",
            (principal_id,))
    except Exception:  # noqa: BLE001 -- a bookkeeping write never refuses anyone
        log.warning("could not record the users.info answer", exc_info=True)
    return "active"


def _vouched_recently(principal_id: str) -> bool:
    hours = cfg.get_int("web_employment_grace_hours", 2)
    try:
        return db.fetch_one(
            "SELECT 1 AS ok FROM slack_liveness WHERE principal_id = %s "
            "   AND active_at > NOW() - make_interval(hours => %s)",
            (principal_id, hours)) is not None
    except Exception:  # noqa: BLE001
        log.warning("could not read slack_liveness", exc_info=True)
        return False


# The end of a Slack outage that the operator declared. While it lies ahead,
# "Slack cannot answer" passes on the QueryHub row alone.
OUTAGE_UNTIL_KEY = "web_employment_outage_until"
# An end time further ahead than this is not used. A forgotten value cannot
# keep the check off for weeks.
OUTAGE_MAX_HOURS = 72


def parse_outage_until(raw: str | None) -> datetime | None:
    """The end time in `raw`, or None when `raw` is empty or not usable.

    The value is ISO 8601 with a UTC offset, such as `2026-12-23T20:00+03:00`.
    A time with no offset is refused: the reader cannot know its zone."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        until = datetime.fromisoformat(text)
    except ValueError:
        return None
    return until if until.tzinfo is not None else None


def outage_until_usable(until: datetime | None) -> bool:
    """True while `until` lies ahead, and at most `OUTAGE_MAX_HOURS` ahead."""
    if until is None:
        return False
    now = datetime.now(timezone.utc)
    return now < until <= now + timedelta(hours=OUTAGE_MAX_HOURS)


def outage_pass() -> bool:
    """True while the operator has declared a Slack outage that has not ended.

    It applies only when Slack cannot answer. An answer of "gone" still
    refuses, and an answer of "active" needs no pass. The enabled requester or
    admin row is then the whole check, as it is with no Slack workspace."""
    try:
        raw = cfg.get_setting(OUTAGE_UNTIL_KEY, "")
    except Exception:  # noqa: BLE001 -- no setting, no pass
        log.warning("could not read %s", OUTAGE_UNTIL_KEY, exc_info=True)
        return False
    until = parse_outage_until(raw)
    if (raw or "").strip() and until is None:
        log.warning("%s holds a value that is not a time with an offset; it is ignored",
                    OUTAGE_UNTIL_KEY)
    return outage_until_usable(until)


def outage_pass_for_write(principal_id: str, what: str) -> bool:
    """`outage_pass()` for a write, with an audit row for each pass.

    The row is the record of which writes went out with no Slack answer. If
    the row cannot be written, there is no pass."""
    if not outage_pass():
        return False
    try:
        audit.log(None, principal_id, None, "employment_outage_pass",
                  {"what": what, "until": cfg.get_setting(OUTAGE_UNTIL_KEY, "")})
    except Exception:  # noqa: BLE001 -- no record, no pass
        log.warning("could not record the outage pass for %s", principal_id, exc_info=True)
        return False
    log.warning("%s for %s passed with no Slack answer (%s)", what, principal_id,
                OUTAGE_UNTIL_KEY)
    return True


def employment_verdict(principal_id: str) -> str:
    """The AUTH.md 'dangerous moment' check at sign-in and refresh, whichever
    provider did the login: "active", "gone", or "unconfirmed".

    When Slack cannot answer, the person passes only if Slack called them
    active within `web_employment_grace_hours`, or while the operator has
    declared a Slack outage (`outage_pass`). A transport error used to pass
    everyone, so during a Slack outage an offboarded person whose rows had not
    been removed yet kept refreshing, for as long as the outage lasted. A write
    asks `slack_employment` itself and does not accept an old answer."""
    state = slack_employment(principal_id)
    if state == "unknown":
        if _vouched_recently(principal_id):
            return "active"
        if outage_pass():
            log.warning("sign-in or refresh for %s passed with no Slack answer (%s)",
                        principal_id, OUTAGE_UNTIL_KEY)
            return "active"
        return "unconfirmed"
    return state


def _panel_login(claims: dict) -> bool:
    """True when the panel (`idp`) says that the person drives this request,
    in a panel session that the person opened with SSO. The claim is in the
    signed assertion (AUTH.md section 1.2). A personal access token, an API
    key, an AI agent and the MCP door get no such claim."""
    return claims.get("panel_login") == "sso"


def signed_in_with_sso(claims: dict) -> bool:
    """True when a person signed in through a browser redirect, and not with a
    password that a program can send. An emergency session of a Jr DBA opens
    only in such a session (emergency.py)."""
    if claims.get("provider") == "idp":
        return _panel_login(claims)
    return claims.get("provider") not in (None, "", "local")


def own_session(claims: dict) -> bool:
    """True when the person signed in to QueryHub: with SSO or with Slack, or
    with a password in the browser. The rows of a Jr DBA's unmasked result go
    only to such a session (jr_dba.py).

    True for the panel (`idp`) only when the person drives the request
    (`_panel_login`). False for a `qh` session with a password: a program
    holds that password, and a model can read along."""
    provider = claims.get("provider")
    if provider == "idp":
        return _panel_login(claims)
    if provider in (None, ""):
        return False
    return provider != "local" or claims.get("client") != "cli"


def employment_checked(claims: dict) -> bool:
    """True when this session's principal is a Slack person to ask about.

    A `local` account has no Slack identity; its liveness is its own row. Any
    other provider (Slack, company SSO, the IdP) resolves to a Slack principal,
    so a test on `provider == "slack"` skipped the check for every sign-in that
    came through SSO."""
    provider = claims.get("provider")
    return bool(provider) and provider != "local"
