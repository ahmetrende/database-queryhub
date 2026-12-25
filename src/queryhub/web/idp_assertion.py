"""Verification of identity assertions from the IDP panel (AUTH.md section 3).

The panel is a BFF: the browser never reaches this service, so a proxied
request carries no cookie. It carries instead a 60-second Ed25519 JWT naming
the VERIFIED corporate address of the human behind it.

This service resolves that address the same way as an OIDC login: by the rule
of `requesters.principal_by_email` (both people tables, one answer or none).
This path calls `requesters.match_email`, which also says why there is no
answer. So this is a third way to prove an existing identity and never a new
authorization subject. The assertion says
who, and nothing about what; authority is read from this service's own tables
afterwards, unchanged.

The assertion is bound to method + path + body, so a captured token cannot be
replayed against a different route or a different statement, and its `jti` is
single-use.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import NamedTuple

import jwt as pyjwt

from .. import config as cfg
from .. import db, requesters

log = logging.getLogger(__name__)

_ALG = "EdDSA"
# The panel mints 60-second assertions. One claiming a longer life was not
# minted as specified, and refusing it keeps the jti ledger's job bounded: a
# jti only has to be remembered while its token can still be accepted.
_MAX_LIFETIME_S = 120
_DEFAULT_SKEW_S = 10
_MAX_SKEW_S = 60


class AssertionError_(Exception):
    """Assertion refused. `code` is a short, log-safe reason."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


# Refusals about the PERSON, not about the panel or the seam. The 401 body
# carries these codes, and the panel shows them to the person, so each has a
# message that says what to do. verify() raises them only after the signature,
# the request binding and the jti pass: a forged token gets the generic
# answer. Every other code is a seam failure, and the 401 body stays generic.
# The log line names it.
PERSON_MESSAGES = {
    "not_onboarded":
        "Refused: QueryHub has no account for this address. Ask an admin to add you.",
    "bad_domain":
        "Refused: this address is outside the allowed domain.",
    "ambiguous_address":
        "Refused: two QueryHub accounts share this address. Ask an admin to fix it.",
}


def canonical_string(method: str, path: str, body: bytes) -> str:
    return f"{method.upper()}\n{path}\n{body.decode('utf-8', 'replace')}"


def body_hash(method: str, path: str, body: bytes) -> str:
    return hashlib.sha256(
        canonical_string(method, path, body).encode("utf-8")).hexdigest()


def _enabled() -> bool:
    return (cfg.get_setting("idp_assertion_enabled", "off") or "").strip().lower() \
        in {"on", "1", "true", "yes"}


def _clock_skew() -> int:
    """Seconds of clock disagreement tolerated between the panel and this host.

    `idp_clock_skew_seconds`, default 10, clamped to 0-60. Without it the
    60-second window depended on two hosts agreeing to the second: a panel
    clock one second ahead minted an `iat` in this service's future, and every
    assertion was refused — logged as a bad signature, which hid the cause.
    """
    raw = cfg.get_setting("idp_clock_skew_seconds", str(_DEFAULT_SKEW_S))
    try:
        seconds = int(str(raw).strip())
    except (TypeError, ValueError):
        return _DEFAULT_SKEW_S
    return max(0, min(seconds, _MAX_SKEW_S))


def _public_key_for(kid: str) -> str | None:
    raw = cfg.get_setting("idp_public_keys", "{}") or "{}"
    try:
        keys = json.loads(raw)
    except ValueError:
        log.error("idp_public_keys is not valid JSON; refusing all assertions")
        return None
    key = keys.get(kid)
    return key if isinstance(key, str) and key.strip() else None


def _claim_jti(jti: str, expires_at: datetime) -> bool:
    """True if this jti was unused. The PRIMARY KEY decides, so a concurrent
    duplicate loses the insert rather than racing a SELECT."""
    row = db.fetch_one(
        "INSERT INTO idp_assertion_jti (jti, expires_at) VALUES (%s, %s) "
        "ON CONFLICT (jti) DO NOTHING RETURNING jti",
        (jti, expires_at),
    )
    if row is None:
        return False
    db.execute("DELETE FROM idp_assertion_jti WHERE expires_at < NOW()")
    return True


class Principal(NamedTuple):
    """Who the assertion resolved to, read from QueryHub's own tables.

    `name` comes from the `requesters`/`admins` row rather than from the
    token's `name` claim, on the same principle as everything else here: the
    panel asserts who is acting, and this service reads what it knows about
    them. Without it, `claims.get("name") or uid` — 41 call sites — renders
    every IdP user as a raw principal id in DMs, the audit feed and the queue.
    """

    id: str
    name: str | None
    #: The panel says that the person drives this request, in a session that
    #: the person opened with SSO. False for a token, an API key, the MCP door
    #: and every panel that does not send the claim.
    own_login: bool = False


def verify(token: str, method: str, path: str, body: bytes) -> Principal:
    """Return the principal for this request, or raise AssertionError_."""
    if not _enabled():
        raise AssertionError_("disabled", "IDP assertions are not enabled.")

    try:
        header = pyjwt.get_unverified_header(token)
    except pyjwt.PyJWTError as e:
        raise AssertionError_("malformed", str(e)) from e

    # The algorithm is pinned from OUR configuration and never read from the
    # token header: doing otherwise is how `alg: none` and an HS256 token
    # signed with the published public key get in.
    kid = header.get("kid") or ""
    public_key = _public_key_for(kid)
    if public_key is None:
        raise AssertionError_("unknown_kid", f"No public key for kid {kid!r}.")

    skew = _clock_skew()
    try:
        claims = pyjwt.decode(
            token, public_key, algorithms=[_ALG],
            audience=cfg.get_setting("idp_audience", "queryhub"),
            issuer=cfg.get_setting("idp_issuer", "idp"),
            leeway=skew,
            options={"require": ["exp", "iat", "sub", "jti", "aud", "iss"]},
        )
    except pyjwt.ExpiredSignatureError as e:
        raise AssertionError_("expired", str(e)) from e
    except pyjwt.ImmatureSignatureError as e:
        # `iat` further ahead than the tolerated skew: the panel's clock is
        # ahead of this host's. Named apart so the log says what happened.
        raise AssertionError_("clock_ahead", str(e)) from e
    except pyjwt.InvalidIssuerError as e:
        raise AssertionError_("bad_issuer", str(e)) from e
    except pyjwt.InvalidAudienceError as e:
        raise AssertionError_("bad_audience", str(e)) from e
    except pyjwt.PyJWTError as e:
        raise AssertionError_("bad_signature", str(e)) from e

    # decode() has already required both to be integers.
    exp, iat = int(claims["exp"]), int(claims["iat"])
    if exp - iat > _MAX_LIFETIME_S:
        raise AssertionError_(
            "too_long_lived",
            f"Assertion lives {exp - iat}s; at most {_MAX_LIFETIME_S}s is accepted.")

    if claims.get("bh") != body_hash(method, path, body):
        raise AssertionError_("body_mismatch",
                              "Assertion is not bound to this request.")

    # Remembered for as long as the token could still pass decode() above:
    # its own expiry plus the skew. A fixed window from now let a token whose
    # life outlasted it be replayed once its ledger row was pruned.
    if not _claim_jti(claims["jti"],
                      datetime.fromtimestamp(exp + skew, timezone.utc)):
        raise AssertionError_("replayed", "Assertion has already been used.")

    email = str(claims["sub"]).strip().lower()
    if not email:
        raise AssertionError_("malformed", "Empty sub claim.")

    # The same domain gate the OIDC providers apply. The panel checks it too,
    # but this is the check that matters: it is the one an attacker who is
    # already past the panel cannot skip. It fails CLOSED, unlike the OIDC
    # logins: this path is a machine speaking for people, and with no domain
    # configured it would accept any address the key's holder chose to name.
    domain = (cfg.get_setting("web_allowed_email_domain", "") or "").strip().lower()
    if not domain:
        raise AssertionError_("no_domain",
                              "web_allowed_email_domain is not set; refusing.")
    if not email.endswith("@" + domain):
        raise AssertionError_("bad_domain", "Address is outside the allowed domain.")

    match = requesters.match_email(email)
    if match.ambiguous:
        # Two different people hold rows with this address. Picking either
        # would hand one person the other's grants, so refusing is the only
        # safe answer. It has its own code because the fix is different: an
        # admin fixes the rows that GET /admin/people/duplicate-addresses
        # lists. An OIDC login still says not_onboarded for it.
        raise AssertionError_("ambiguous_address",
                              "Two QueryHub accounts share that address.")
    row = match.row
    if row is None:
        # Deliberately not "unknown user": the address may be perfectly well
        # known to the company and simply have no QueryHub standing.
        raise AssertionError_("not_onboarded",
                              "No QueryHub account is registered to that address.")
    # Read from the signed claims only, and only the exact value counts.
    return Principal(row["slack_user_id"], row.get("name"),
                     claims.get("login") == "sso")
