"""Read-only top-queries view for one PostgreSQL database.

A super-admin opens it from Admin > Sessions > Top queries. It reads
`pg_stat_statements` with the target's READ-ONLY login and lists the top
statements by total time, mean time, calls, rows or shared blocks read.

Rules:

- PostgreSQL only. SQL Server (Query Store) is not supported yet.
- The extension's view lives in the database where CREATE EXTENSION ran. The
  module checks `pg_extension` in the chosen database first. It never creates
  the extension.
- The time columns changed name in extension version 1.8 (PostgreSQL 13):
  `total_time` became `total_exec_time`. The module reads the installed
  extension version. It falls back to `server_version_num` when the version
  string does not parse.
- Query text is other people's SQL. It goes through the same PII mask as the
  session viewer. A masking error hides the text.

Row shape:

    {queryid, calls, totalMs, meanMs, maxMs, rows, sharedBlksHit,
     sharedBlksRead, tempBlksWritten, hitPct, query, queryHidden,
     queryTruncated}
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from . import session_viewer as sv
from . import targets

log = logging.getLogger(__name__)

TIMEOUT_SEC = 5
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
QUERY_CHARS = 2000

UNSUPPORTED = "Top queries work on PostgreSQL only. SQL Server is not supported yet."
NOTE_NOT_LOADED = ("pg_stat_statements is installed in {db} but the server does not "
                   "load it. Add it to shared_preload_libraries.")
NOTE_NOT_INSTALLED = "pg_stat_statements is not installed in {db}."

# The order keys the API accepts. Each value names the column of the
# normalized row. The SQL expression comes from _order_expr().
ORDER_KEYS = ("total", "mean", "calls", "rows", "read")


class NotSupported(ValueError):
    """The engine has no top-queries view. The route answers 501."""


VERSION_SQL = "SELECT current_setting('server_version_num')::int AS version_num"
EXTENSION_SQL = ("SELECT extversion FROM pg_extension "
                 " WHERE extname = 'pg_stat_statements'")
STATS_RESET_SQL = "SELECT stats_reset FROM pg_stat_statements_info"


def _ext_version(text: Any) -> tuple[int, ...] | None:
    """'1.10' -> (1, 10). None when the string does not parse."""
    try:
        return tuple(int(p) for p in str(text).split("."))
    except (TypeError, ValueError):
        return None


def time_columns(version_num: int | None, extversion: Any) -> tuple[str, str, str]:
    """(total, mean, max) column names for the installed extension.

    The extension version decides, because a server upgraded to 13 still has
    the old view until ALTER EXTENSION ... UPDATE runs."""
    ext = _ext_version(extversion)
    if ext is not None:
        new = ext >= (1, 8)
    else:
        new = (version_num or 0) >= 130000
    if new:
        return "total_exec_time", "mean_exec_time", "max_exec_time"
    return "total_time", "mean_time", "max_time"


def has_info_view(version_num: int | None, extversion: Any) -> bool:
    """pg_stat_statements_info came with extension 1.9 (PostgreSQL 14)."""
    ext = _ext_version(extversion)
    return (version_num or 0) >= 140000 and ext is not None and ext >= (1, 9)


def clamp_limit(limit: Any) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, n))


def _order_expr(order_by: str, cols: tuple[str, str, str]) -> str:
    total, mean, _ = cols
    return {"total": total, "mean": mean, "calls": "calls", "rows": "rows",
            "read": "shared_blks_read"}[order_by]


def build_sql(cols: tuple[str, str, str], order_by: str) -> str:
    """The main read. Every name in it comes from a fixed list, never from
    the request. The limit is a bound parameter."""
    total, mean, mx = cols
    return (
        "SELECT queryid::text AS queryid, calls, "
        f"       {total} AS total_ms, {mean} AS mean_ms, {mx} AS max_ms, rows, "
        "       shared_blks_hit, shared_blks_read, temp_blks_written, "
        f"      left(query, {QUERY_CHARS}) AS query, length(query) AS query_len "
        "  FROM pg_stat_statements "
        " WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
        f" ORDER BY {_order_expr(order_by, cols)} DESC NULLS LAST "
        " LIMIT %s"
    )


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalize(row: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """One pg_stat_statements row in the API shape. The second value is True
    when PostgreSQL hid the text from this login."""
    raw = row.get("query")
    no_privilege = raw == sv._PG_HIDDEN_TEXT
    if no_privilege:
        query, hidden = None, True
    else:
        query, hidden = sv._mask_query(raw)
    hit, read = _int(row.get("shared_blks_hit")), _int(row.get("shared_blks_read"))
    total_blks = (hit or 0) + (read or 0)
    qlen = _int(row.get("query_len")) or 0
    return {
        "queryid": None if row.get("queryid") is None else str(row["queryid"]),
        "calls": _int(row.get("calls")),
        "totalMs": _num(row.get("total_ms")),
        "meanMs": _num(row.get("mean_ms")),
        "maxMs": _num(row.get("max_ms")),
        "rows": _int(row.get("rows")),
        "sharedBlksHit": hit,
        "sharedBlksRead": read,
        "tempBlksWritten": _int(row.get("temp_blks_written")),
        "hitPct": round(100.0 * (hit or 0) / total_blks, 1) if total_blks else None,
        "query": query,
        "queryHidden": hidden,
        "queryTruncated": bool(query) and qlen > QUERY_CHARS,
    }, no_privilege


def _one(cur: Any, sql: str, params: Any = None) -> dict[str, Any] | None:
    if params is None:
        cur.execute(sql)
    else:
        cur.execute(sql, params)
    names = sv._column_names(cur.description or [])
    rows = cur.fetchall()
    return dict(zip(names, rows[0])) if rows else None


def read(cur: Any, database: str, order_by: str, limit: int) -> dict[str, Any]:
    """All reads on one open cursor. Returns the body without engine and time."""
    ver = _one(cur, VERSION_SQL) or {}
    version_num = _int(ver.get("version_num"))
    ext = _one(cur, EXTENSION_SQL)
    base: dict[str, Any] = {"serverVersionNum": version_num, "extensionVersion": None,
            "installed": False, "statsReset": None, "rows": [], "notes": []}
    if ext is None:
        base["notes"].append(NOTE_NOT_INSTALLED.format(db=database))
        return base
    base["installed"] = True
    base["extensionVersion"] = ext.get("extversion")
    cols = time_columns(version_num, ext.get("extversion"))
    try:
        cur.execute(build_sql(cols, order_by), (limit,))
    except Exception as e:  # noqa: BLE001 - one known cause gets a plain note
        if "shared_preload_libraries" in str(e):
            base["notes"].append(NOTE_NOT_LOADED.format(db=database))
            return base
        raise
    names = sv._column_names(cur.description or [])
    any_hidden = False
    for raw in cur.fetchall():
        r, no_privilege = normalize(dict(zip(names, raw)))
        any_hidden = any_hidden or no_privilege
        base["rows"].append(r)
    if any_hidden:
        base["notes"].append(sv.NOTE_PG_NO_STATS)
    if has_info_view(version_num, ext.get("extversion")):
        info = _one(cur, STATS_RESET_SQL) or {}
        base["statsReset"] = sv._iso(info.get("stats_reset"))
    return base


def read_top_queries(target: Any, dbname: str, order_by: str = "total",
                     limit: Any = DEFAULT_LIMIT) -> dict[str, Any]:
    """Top statements of `dbname` on `target`, read with the RO login.

    Raises NotSupported for an engine other than PostgreSQL, ValueError for
    an unknown order key, LookupError when the RO credential is missing, and
    the driver's own error when the target is unreachable."""
    engine = (getattr(target, "engine", None) or "postgres").lower()
    if engine != "postgres":
        raise NotSupported(UNSUPPORTED)
    order_by = (order_by or "total").strip().lower()
    if order_by not in ORDER_KEYS:
        raise ValueError("Unknown order. Use one of: " + ", ".join(ORDER_KEYS) + ".")
    n = clamp_limit(limit)
    user, password = targets.get_credentials(target.id, "ro")
    fetched_at = datetime.now(timezone.utc).isoformat()

    with sv._connect_pg(target, user, password, dbname,
                        timeout_sec=TIMEOUT_SEC) as conn:
        with conn.cursor() as cur:
            body = read(cur, dbname, order_by, n)
        conn.rollback()

    return {"engine": engine, "database": dbname, "fetchedAt": fetched_at,
            "orderBy": order_by, "limit": n, **body}
