"""Service keys: the machine identity of the service door (/api/service/v1).

A service (for example a Slack bot that handles access requests) sends
`Authorization: Bearer qhs_<prefix>_<secret>`. The prefix is 8 hex characters
and is not secret. The secret is 32 random bytes in base64url (43 characters).
QueryHub keeps only the sha256 of the whole key, so a person who reads the
database cannot use a key. The key shows once, when `scripts/service_key.py`
creates it.

One row is one key (migration 227). A service can have two live keys, so that
the operator can rotate a key with no gap: create the new key, move the service
to it, then revoke the old key. `create_key` refuses a third live key.

A key with the scope `dm:send` also holds `dm_recipients` (migration 248): the
Slack user ids that the key can DM. The list is fixed when the key is created.

A service key is never a person. The audit actor of a service call is
`svc:<name>`, and no grant, team or admin row can name that id.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass

from . import audit, db

log = logging.getLogger(__name__)

#: The scopes a key can hold. `access:read` reads access. `access:write`
#: changes access. `dm:send` sends a DM to the recipients of the key.
#: `sql:write` runs SQL as the admin role of a connection.
SCOPES = ("access:read", "access:write", "dm:send", "sql:write")

#: This scope is alone on its key (migration 249).
SQL_SCOPE = "sql:write"

DM_SCOPE = "dm:send"
#: The most recipients that one `dm:send` key can have.
MAX_DM_RECIPIENTS = 10
# A Slack user id.
_RECIPIENT_RE = re.compile(r"^[UW][A-Z0-9]{6,20}$")

#: The most live (not revoked) keys that one service name can have.
MAX_LIVE_KEYS = 2

#: The audit actor id of a service is this prefix plus its name.
ACTOR_PREFIX = "svc:"

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_KEY_RE = re.compile(r"^qhs_([0-9a-f]{8})_([A-Za-z0-9_-]{43})$")
_PREFIX_RE = re.compile(r"^[0-9a-f]{8}$")

# `last_used_at` changes at most once in this many seconds for one key. A busy
# service then does not write one row for each call.
_LAST_USED_EVERY_SEC = 60

# One lock for every key change. Two operators who create keys at the same
# time cannot both pass the limit of two, and a new prefix cannot collide.
_LOCK_ID = 727_227


@dataclass(frozen=True)
class ServicePrincipal:
    """A service that a valid key identifies."""

    id: int
    name: str
    key_prefix: str
    scopes: frozenset[str]
    dm_recipients: tuple[str, ...] = ()

    @property
    def actor_id(self) -> str:
        """The audit actor id: `svc:<name>`."""
        return f"{ACTOR_PREFIX}{self.name}"


def _sha256(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key() -> tuple[str, str, str]:
    """A fresh key: (key, prefix, sha256 of the key). Writes nothing."""
    prefix = secrets.token_hex(4)
    key = f"qhs_{prefix}_{secrets.token_urlsafe(32)}"
    return key, prefix, _sha256(key)


def looks_like_key(raw: str | None) -> bool:
    """True when `raw` has the shape of a service key. Reads nothing."""
    return bool(_KEY_RE.match(raw or ""))


def authenticate(raw: str | None) -> ServicePrincipal | None:
    """The service that `raw` identifies, or None.

    None for a value that is not a key, an unknown prefix, a wrong secret, a
    disabled key and a revoked key. The caller gives the same 401 for each, so
    the answer does not tell a caller which part was wrong. The hash compare
    takes the same time for every secret (`hmac.compare_digest`).
    """
    m = _KEY_RE.match(raw or "")
    if not m:
        return None
    row = db.fetch_one(
        "SELECT id, name, key_prefix, key_sha256, scopes, dm_recipients, "
        "       (last_used_at IS NULL OR last_used_at < NOW() - "
        "        make_interval(secs => %s)) AS stale "
        "  FROM service_principal "
        " WHERE key_prefix = %s AND enabled AND revoked_at IS NULL",
        (_LAST_USED_EVERY_SEC, m.group(1)))
    # Hash the key in each case, so an unknown prefix does not answer faster.
    digest = _sha256(raw or "")
    if row is None:
        return None
    if not hmac.compare_digest(row["key_sha256"], digest):
        return None
    if row.get("stale"):
        try:
            db.execute("UPDATE service_principal SET last_used_at = NOW() "
                       " WHERE id = %s", (row["id"],))
        except Exception:  # noqa: BLE001 -- bookkeeping never refuses a call
            log.warning("could not record last_used_at of a service key",
                        exc_info=True)
    return ServicePrincipal(id=int(row["id"]), name=row["name"],
                            key_prefix=row["key_prefix"],
                            scopes=frozenset(row.get("scopes") or ()),
                            dm_recipients=tuple(row.get("dm_recipients") or ()))


def check_scopes(scopes: list[str] | tuple[str, ...]) -> list[str]:
    """The scopes in a fixed order, or ValueError for an unknown or empty list."""
    want = [s.strip() for s in scopes if s and s.strip()]
    if not want:
        raise ValueError("Give at least one scope.")
    bad = sorted(set(want) - set(SCOPES))
    if bad:
        raise ValueError(f"Unknown scope: {', '.join(bad)}. "
                         f"Use {', '.join(SCOPES)}.")
    if SQL_SCOPE in want and len(set(want)) > 1:
        raise ValueError(f"Give {SQL_SCOPE} no other scope. Create one key for "
                         "SQL and one key for the other scopes.")
    return [s for s in SCOPES if s in want]


def _check_recipients(scopes: list[str], recipients: list[str] | None) -> list[str]:
    """The DM recipients in the given order, or ValueError."""
    want = [r.strip() for r in recipients or [] if r and r.strip()]
    if DM_SCOPE not in scopes:
        if want:
            raise ValueError(f"Give DM recipients only with the {DM_SCOPE} scope.")
        return []
    if not want:
        raise ValueError(f"The {DM_SCOPE} scope needs at least one DM recipient.")
    if len(want) > MAX_DM_RECIPIENTS:
        raise ValueError(f"Give at most {MAX_DM_RECIPIENTS} DM recipients.")
    bad = [r for r in want if not _RECIPIENT_RE.fullmatch(r)]
    if bad:
        raise ValueError(f"Not a Slack user id: {bad[0]}.")
    if len(set(want)) != len(want):
        raise ValueError("Give each DM recipient once.")
    return want


def create_key(name: str, scopes: list[str], created_by: str,
               dm_recipients: list[str] | None = None) -> tuple[str, dict]:
    """Create a key for `name`. Returns (key, row without the hash).

    The key is in the return value only. Show it once and do not log it.
    ValueError for a bad name, a bad scope, bad DM recipients, an empty
    `created_by` or a third live key. The row and its audit row commit together.
    """
    if not NAME_RE.match(name or ""):
        raise ValueError("The name must be 2 to 32 characters: a-z, 0-9 and '-', "
                         "and it must start with a letter.")
    ordered = check_scopes(scopes)
    if not (created_by or "").strip():
        raise ValueError("Give your principal id for the audit row.")
    recipients = _check_recipients(ordered, dm_recipients)
    with db.transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cur.execute("SELECT count(*) AS n FROM service_principal "
                    " WHERE name = %s AND revoked_at IS NULL", (name,))
        live = int(cur.fetchone()["n"])
        if live >= MAX_LIVE_KEYS:
            raise ValueError(
                f"'{name}' has {live} live keys. Revoke one first: "
                f"a service can have {MAX_LIVE_KEYS} live keys.")
        for _ in range(5):
            key, prefix, digest = new_key()
            cur.execute("SELECT 1 FROM service_principal WHERE key_prefix = %s",
                        (prefix,))
            if cur.fetchone() is None:
                break
        else:  # pragma: no cover -- 5 collisions in 2^32 do not occur
            raise RuntimeError("could not find a free key prefix")
        cur.execute(
            "INSERT INTO service_principal "
            "  (name, key_prefix, key_sha256, scopes, created_by, dm_recipients) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "RETURNING id, name, key_prefix, scopes, enabled, created_by, "
            "          created_at, dm_recipients",
            (name, prefix, digest, ordered, created_by.strip(), recipients))
        row = dict(cur.fetchone())
        audit.log_in(cur, None, created_by.strip(), created_by.strip(),
                     "service_key_created",
                     {"service": name, "service_principal_id": row["id"],
                      "key_prefix": prefix, "scopes": ordered,
                      "dm_recipients": recipients, "live_keys": live + 1})
    return key, row


def revoke_key(prefix: str, revoked_by: str) -> dict | None:
    """Revoke the live key with this prefix. Returns its row, or None when no
    live key has the prefix. The next call with the key gets 401."""
    if not _PREFIX_RE.match(prefix or ""):
        raise ValueError("The prefix is 8 hex characters, for example 1a2b3c4d.")
    if not (revoked_by or "").strip():
        raise ValueError("Give your principal id for the audit row.")
    with db.transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cur.execute(
            "UPDATE service_principal SET revoked_at = NOW(), revoked_by = %s "
            " WHERE key_prefix = %s AND revoked_at IS NULL "
            "RETURNING id, name, key_prefix, scopes, revoked_at",
            (revoked_by.strip(), prefix))
        row = cur.fetchone()
        if row is None:
            return None
        row = dict(row)
        audit.log_in(cur, None, revoked_by.strip(), revoked_by.strip(),
                     "service_key_revoked",
                     {"service": row["name"], "service_principal_id": row["id"],
                      "key_prefix": prefix})
    return row


def list_keys() -> list[dict]:
    """Every key, live keys first. The hash is not in the rows."""
    return db.fetch_all(
        "SELECT id, name, key_prefix, scopes, enabled, created_by, created_at, "
        "       last_used_at, revoked_at, revoked_by, dm_recipients "
        "  FROM service_principal "
        " ORDER BY (revoked_at IS NOT NULL), name, created_at")
