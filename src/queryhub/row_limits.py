"""Per-user result-row-limit overrides (time-bounded).

The global bot_config.max_rows caps how many rows a result file holds;
bot_config.csv_size_mb caps its byte size. Some users need far more for
exports. `set_override` grants a user a higher row cap for a period
(expires_at); `effective_caps` resolves the row + size caps for a given
requester, so the executor uses per-user limits transparently. An expired
or absent override falls back to the global caps — the feature is inert
until an override exists.

The size cap scales with the row cap (up to a hard ceiling) so a genuinely
large export isn't killed by the byte guard the moment the row cap is
raised; the guard stays as a runaway backstop.
"""
from __future__ import annotations

import datetime
import logging

from . import admins
from . import config as cfg
from . import db

log = logging.getLogger(__name__)


def _override_rows(principal_id: str) -> int | None:
    """Active (unexpired) override row cap for a user, or None."""
    row = db.fetch_one(
        "SELECT max_rows FROM user_row_limit_overrides "
        "WHERE slack_user_id = %s "
        "  AND (expires_at IS NULL OR expires_at > now())",
        (principal_id,),
    )
    return row["max_rows"] if row else None


def effective_caps(principal_id: str) -> tuple[int, int]:
    """Return (max_rows, max_csv_bytes) for this requester. An active
    override raises the row cap above the global default and scales the
    size cap with it, bounded by bot_config.csv_size_mb_ceiling."""
    base_rows = cfg.get_int("max_rows", 1000)
    base_mb = cfg.get_int("csv_size_mb", 10)
    ceiling_mb = cfg.get_int("csv_size_mb_ceiling", 100)

    # A super-admin runs without tier gates and without an approver, but NOT
    # without a row cap: the cap is what stops a mistyped SELECT from filling the
    # disk, and that is a resource guard rather than an authorization one. Their
    # floor is raised by config instead of removed, and it defaults to the global
    # cap — so this key is inert until someone sets it deliberately.
    #
    # Read live, like every other authority question here: no cache, and the
    # answer can change between two submissions.
    floor = base_rows
    floor_mb = 0
    if admins.is_super_admin(principal_id):
        floor = max(floor, cfg.get_int("super_admin_max_rows", base_rows))
        # A size floor of its own, because the scaled size below is DERIVED from
        # the row count and therefore cannot express "more bytes at the same
        # rows". At 100k rows the derivation yields 200 MB, so asking for 500
        # was unreachable no matter how high `csv_size_mb_ceiling` went — the
        # ceiling only ever trims. Symmetric with the row floor: inert until set.
        floor_mb = cfg.get_int("super_admin_max_mb", 0)

    rows = max(base_rows, floor, _override_rows(principal_id) or 0)
    if rows > base_rows:
        scaled = round(base_mb * rows / max(base_rows, 1))
        mb = min(ceiling_mb, max(base_mb, scaled))
    else:
        mb = base_mb
    # The floor is applied AFTER the ceiling, and deliberately outranks it: the
    # ceiling exists to stop a row-count override dragging the size cap up by
    # accident, while this is somebody naming the number on purpose.
    mb = max(mb, floor_mb)
    return rows, mb * 1024 * 1024


def get_override(principal_id: str) -> dict | None:
    """The user's override row (active or expired), for display/audit."""
    return db.fetch_one(
        "SELECT slack_user_id, max_rows, expires_at, reason, granted_by, "
        "       granted_at, (expires_at IS NOT NULL AND expires_at <= now()) "
        "         AS expired "
        "FROM user_row_limit_overrides WHERE slack_user_id = %s",
        (principal_id,),
    )


# The highest per-person row cap an admin can set. No bot_config key holds a
# row ceiling: the size cap (`csv_size_mb_ceiling`) is the real backstop, and it
# stops a wide result long before this count. This limit only stops a typo, such
# as one zero too many. The largest override in use so far was 500,000 rows.
OVERRIDE_MAX_ROWS = 1_000_000


def default_rows() -> int:
    """The global row cap (bot_config `max_rows`). It applies to a person with
    no active override."""
    return cfg.get_int("max_rows", 1000)


_UPSERT = (
    "INSERT INTO user_row_limit_overrides "
    "  (slack_user_id, max_rows, expires_at, reason, granted_by) "
    "VALUES (%s, %s, %s, %s, %s) "
    "ON CONFLICT (slack_user_id) DO UPDATE SET "
    "  max_rows = EXCLUDED.max_rows, expires_at = EXCLUDED.expires_at, "
    "  reason = EXCLUDED.reason, granted_by = EXCLUDED.granted_by, "
    "  granted_at = now()")


def set_override(*, principal_id: str, max_rows: int,
                 expires_at: datetime.datetime | None,
                 reason: str | None, granted_by: str | None,
                 cur=None) -> None:
    """Grant / update a user's row-limit override. expires_at=None means no
    expiry (discouraged — prefer a period).

    Pass `cur` to write inside the caller's transaction, so the caller can
    write its audit row in the same commit. Without it, the write commits
    on its own."""
    params = (principal_id, max_rows, expires_at, reason, granted_by)
    if cur is not None:
        cur.execute(_UPSERT, params)
    else:
        db.execute(_UPSERT, params)
    log.info("row-limit override set: %s -> %s rows (expires %s) by %s",
             principal_id, max_rows, expires_at, granted_by)


def remove_override(cur, principal_id: str) -> dict | None:
    """Delete a user's override inside the caller's transaction. Returns the
    deleted row, or None when the user had no override."""
    cur.execute(
        "DELETE FROM user_row_limit_overrides WHERE slack_user_id = %s "
        "RETURNING max_rows, expires_at, reason", (principal_id,))
    row = cur.fetchone()
    if row is not None:
        log.info("row-limit override removed: %s (was %s rows)",
                 principal_id, row.get("max_rows"))
    return row
