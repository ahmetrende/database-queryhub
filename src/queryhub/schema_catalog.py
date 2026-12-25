"""Schema catalog: snapshot target schemas into the bot DB + query them.

The snapshot side connects to each target with the RO credential, reads
pg_catalog (tables, columns, indexes, FKs — partitions collapsed into
their parent), and swaps the rows for that (target, database) in one
bot-DB transaction. Run hourly by scripts/refresh_schema_catalog.py.

The query side serves the /sql modal's schema browser and the
tables / schema / findcol subcommands — bot-DB reads only, so browsing
never touches a target and fits Slack's ack deadlines.
"""
from __future__ import annotations

import json
import logging
import re
import threading

import psycopg

from . import audit
from . import config as cfg
from . import db
from . import engines

log = logging.getLogger(__name__)

# Everything under these schemas is Postgres plumbing, not user data.
_SYSTEM_SCHEMAS_SQL = (
    "n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg\\_toast%' "
    "AND n.nspname NOT LIKE 'pg\\_temp%'"
)

_RELKIND_LABELS = {
    "r": "table",
    "p": "partitioned",
    "m": "matview",
    "v": "view",
    "f": "foreign",
}

# One row per visible relation; partition children excluded, parents
# aggregated over pg_partition_tree (rows from leaves, bytes from the
# whole tree). reltuples is -1 before the first VACUUM/ANALYZE.
_TABLES_SQL = f"""
SELECT
    n.nspname AS schema_name,
    c.relname AS table_name,
    c.relkind::text AS relkind,
    CASE WHEN c.relkind = 'p' THEN COALESCE((
            SELECT sum(GREATEST(ch.reltuples, 0))::bigint
            FROM pg_partition_tree(c.oid) t
            JOIN pg_class ch ON ch.oid = t.relid
            WHERE t.isleaf), 0)
         ELSE GREATEST(c.reltuples, 0)::bigint
    END AS row_estimate,
    CASE WHEN c.relkind = 'p' THEN COALESCE((
            SELECT sum(pg_total_relation_size(t.relid))
            FROM pg_partition_tree(c.oid) t), 0)
         WHEN c.relkind IN ('r', 'm') THEN pg_total_relation_size(c.oid)
         ELSE NULL
    END AS total_bytes,
    CASE WHEN c.relkind = 'p' THEN (
            SELECT count(*)::int FROM pg_inherits i WHERE i.inhparent = c.oid)
         ELSE NULL
    END AS partition_count,
    CASE WHEN c.relkind = 'p' THEN pg_get_partkeydef(c.oid) END AS partition_key,
    (SELECT jsonb_agg(jsonb_build_object('name', ci.relname,
                                         'def', pg_get_indexdef(ix.indexrelid))
                      ORDER BY ci.relname)
       FROM pg_index ix JOIN pg_class ci ON ci.oid = ix.indexrelid
      WHERE ix.indrelid = c.oid) AS indexes,
    (SELECT jsonb_agg(jsonb_build_object('name', con.conname,
                                         'def', pg_get_constraintdef(con.oid),
                                         'ref_schema', (SELECT rn.nspname
                                                          FROM pg_class rc
                                                          JOIN pg_namespace rn ON rn.oid = rc.relnamespace
                                                         WHERE rc.oid = con.confrelid))
                      ORDER BY con.conname)
       FROM pg_constraint con
      WHERE con.conrelid = c.oid AND con.contype = 'f') AS foreign_keys,
    obj_description(c.oid, 'pg_class') AS comment
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'm', 'v', 'f')
  AND NOT c.relispartition
  AND {_SYSTEM_SCHEMAS_SQL}
ORDER BY n.nspname, c.relname
"""

_COLUMNS_SQL = f"""
SELECT
    n.nspname AS schema_name,
    c.relname AS table_name,
    a.attnum AS ordinal,
    a.attname AS column_name,
    format_type(a.atttypid, a.atttypmod) AS data_type,
    a.attnotnull AS not_null,
    pg_get_expr(d.adbin, d.adrelid) AS default_expr,
    EXISTS (SELECT 1 FROM pg_index i
             WHERE i.indrelid = c.oid AND i.indisprimary
               AND a.attnum = ANY (i.indkey)) AS is_pk,
    EXISTS (SELECT 1 FROM pg_index i
             WHERE i.indrelid = c.oid
               AND a.attnum = ANY (i.indkey)) AS in_index,
    col_description(a.attrelid, a.attnum) AS comment
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attnum > 0
  AND NOT a.attisdropped
  AND c.relkind IN ('r', 'p', 'm', 'v', 'f')
  AND NOT c.relispartition
  AND {_SYSTEM_SCHEMAS_SQL}
ORDER BY n.nspname, c.relname, a.attnum
"""

# Databases hidden from QueryHub everywhere — never snapshotted, never
# listed in any picker/browser on any target. `rdsadmin` refuses non-super
# connections; `postgres` is the empty default maintenance DB nobody
# queries. See also inventory.list_databases_for_endpoint (the /sql modal
# path), which excludes `postgres` too.
_HIDDEN_DATABASES = ("rdsadmin", "postgres")

# The longest comment that the catalog stores. A longer comment is cut and ends
# with an ellipsis.
COMMENT_MAX_CHARS = 1000


def clean_comment(value) -> str | None:
    """Return a table or column comment as the catalog stores it.

    The function strips the text. It returns None for an empty comment. It cuts
    a comment longer than COMMENT_MAX_CHARS and ends it with an ellipsis."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > COMMENT_MAX_CHARS:
        text = text[:COMMENT_MAX_CHARS - 1].rstrip() + "…"
    return text

# Databases worth snapshotting on an instance. `can_connect` says whether the
# login may open each one. The listing alone does not say, and a snapshot of a
# database that refuses the login can only fail.
_DATABASES_SQL = """
SELECT datname, has_database_privilege(datname, 'CONNECT') AS can_connect
FROM pg_database
WHERE datallowconn AND NOT datistemplate
  AND datname <> ALL(%s)
ORDER BY datname
"""


# ---------- snapshot (write side) ------------------------------------------


def list_target_databases(target, password: str) -> list[str]:
    """Databases on the target instance that the login may open, read via its
    default database. The listing leaves out a database that refuses the login
    and logs its name, so the refresh does not fail on it once an hour."""
    engine = getattr(target, "engine", None) or "postgres"
    if engine == "athena":
        # No connection and no password: the catalog is Glue, reached under
        # the role this target names.
        from . import athena_exec
        return athena_exec.catalog_databases(athena_exec.config_of(target))
    if engine == "mssql":
        from . import mssql_exec
        return mssql_exec.catalog_databases(
            target.host, target.port, target.default_database,
            target.username, password)
    if engine == "clickhouse":
        from . import clickhouse_exec
        return clickhouse_exec.catalog_databases(
            target.host, target.port, target.username, password)
    with _connect(target, password, target.default_database) as conn:
        with conn.cursor() as cur:
            cur.execute(_DATABASES_SQL, (list(_HIDDEN_DATABASES),))
            rows = cur.fetchall()
    closed = [name for name, can_connect in rows if not can_connect]
    if closed:
        log.info("%s: left out %s, the login has no CONNECT privilege",
                 target.alias, ", ".join(closed))
    return [name for name, can_connect in rows if can_connect]


def _connect(target, password: str | None, database: str):
    return psycopg.connect(
        host=target.host,
        port=target.port,
        dbname=database,
        user=target.username,
        password=password,
        connect_timeout=8,
        **cfg.target_ssl_kwargs(target.host),
        application_name="queryhub:schema-snapshot",
        options="-c statement_timeout=60000 -c default_transaction_read_only=on",
    )


def _routines(target, password: str | None, database: str) -> list[dict]:
    """Callable routines in one database, per the engine's own catalog query.

    Engine-modular by construction: the SQL lives on the EngineSpec, so an engine
    with no routine scan yields nothing instead of having a Postgres query run
    against it. Failure is NON-FATAL — a missing suggestion pool must never cost
    the tables-and-columns snapshot, which is what the schema browser needs.
    """
    spec = engines.spec(getattr(target, "engine", None))
    if not spec.routines_sql:
        return []
    try:
        if spec.driver == "pyodbc":
            from . import mssql_exec
            return mssql_exec.catalog_rows(
                target.host, target.port, database, target.username, password,
                spec.routines_sql)
        with _connect(target, password, database) as conn:
            with conn.cursor() as cur:
                cur.execute(spec.routines_sql)
                cols = [d.name for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as exc:                       # noqa: BLE001
        log.warning("routine scan failed for %s/%s: %s",
                    getattr(target, "alias", target.id), database, exc)
        return []


# The tree scans of migration 232, by name -> (EngineSpec field, cap).
_OBJECT_SCANS = {
    "partitions": ("partitions_sql", engines.CATALOG_PARTITIONS_CAP),
    "sequences": ("sequences_sql", engines.CATALOG_OBJECTS_CAP),
    "triggers": ("triggers_sql", engines.CATALOG_OBJECTS_CAP),
    "types": ("types_sql", engines.CATALOG_OBJECTS_CAP),
}
# The kind that each scan writes to schema_objects.
_OBJECT_KIND = {"sequences": "sequence", "triggers": "trigger", "types": "type"}
# A longer text in a type summary is cut. An enum can have hundreds of labels.
_SUMMARY_MAX_CHARS = 500


def _object_scans(target, password: str | None,
                  database: str) -> dict[str, list[dict] | None]:
    """Partitions, sequences, triggers and types of one database, per the
    engine's own catalog queries, on ONE connection.

    Returns {scan: rows}. The value is [] when the engine has no such scan, so
    the sync clears old rows of that kind. It is None when the scan failed, so
    the sync keeps the last good rows. Failure is NON-FATAL, as for routines:
    the tables and columns are what the tree needs first. A list longer than
    the cap is cut to the cap and logged."""
    spec = engines.spec(getattr(target, "engine", None))
    queries = {name: getattr(spec, field) for name, (field, _cap) in _OBJECT_SCANS.items()
               if getattr(spec, field, None)}
    out: dict[str, list[dict] | None] = {name: [] for name in _OBJECT_SCANS}
    if not queries:
        return out
    where = f"{getattr(target, 'alias', target.id)}/{database}"
    try:
        if spec.driver == "pyodbc":
            from . import mssql_exec
            got = mssql_exec.catalog_rows_many(
                target.host, target.port, database, target.username, password,
                queries)
        else:
            got = {}
            with _connect(target, password, database) as conn:
                for name, sql in queries.items():
                    try:
                        with conn.cursor() as cur:
                            cur.execute(sql)
                            cols = [d.name for d in cur.description]
                            got[name] = [dict(zip(cols, row)) for row in cur.fetchall()]
                    except Exception as exc:       # noqa: BLE001
                        log.warning("%s scan failed for %s: %s", name, where,
                                    type(exc).__name__)
                        got[name] = None
                        conn.rollback()            # the next scan needs a clean txn
    except Exception as exc:                       # noqa: BLE001
        log.warning("object scans failed for %s: %s", where, type(exc).__name__)
        return {name: (None if name in queries else []) for name in _OBJECT_SCANS}
    for name, rows in got.items():
        cap = _OBJECT_SCANS[name][1]
        if rows is not None and len(rows) > cap:
            log.info("%s scan for %s: more than %d rows, list cut", name, where, cap)
            rows = rows[:cap]
        out[name] = rows
    return out


def _text(value) -> str | None:
    """A catalog value as text, or None."""
    return None if value is None else str(value)


def _object_rows(scan: str, rows: list[dict]) -> list[tuple]:
    """(schema, name, parent, detail) per row of one object scan. The detail
    keys are short, because the route sends them as they are stored."""
    out = []
    for r in rows:
        if scan == "sequences":
            detail = {"type": _text(r.get("data_type")),
                      "start": _text(r.get("start_value")),
                      "inc": _text(r.get("increment_by")),
                      "min": _text(r.get("min_value")),
                      "max": _text(r.get("max_value")),
                      "cycle": bool(r.get("cycle"))}
            parent = ""
        elif scan == "triggers":
            detail = {"timing": _text(r.get("timing")),
                      "events": _text(r.get("events")),
                      "enabled": bool(r.get("enabled")),
                      "level": _text(r.get("level")),
                      "fn": _text(r.get("function_name"))}
            parent = r.get("parent_name") or ""
        else:
            summary = _text(r.get("summary"))
            if summary and len(summary) > _SUMMARY_MAX_CHARS:
                summary = summary[:_SUMMARY_MAX_CHARS - 1].rstrip() + "…"
            detail = {"kind": _text(r.get("type_kind")), "summary": summary}
            parent = ""
        out.append((r.get("schema_name") or "", r["object_name"], parent, detail))
    return out


def _sync_objects(cur, target_id: int, database: str, scan: str,
                  rows: list[dict] | None) -> None:
    """Diff one kind of schema_objects for a (target, database), the way
    _sync_routines does. None (the scan failed) leaves the stored rows alone."""
    if rows is None:
        return
    kind = _OBJECT_KIND[scan]
    if not rows:
        cur.execute("DELETE FROM schema_objects "
                    " WHERE target_server_id = %s AND database_name = %s "
                    "   AND object_kind = %s", (target_id, database, kind))
        return
    seen: dict[tuple, tuple] = {}
    for r in _object_rows(scan, rows):
        seen.setdefault(r[:3], r)
    c = list(zip(*[(s, n, p, json.dumps(d, sort_keys=True))
                   for s, n, p, d in seen.values()]))
    cur.execute(
        "INSERT INTO schema_objects (target_server_id, database_name, "
        "  object_kind, schema_name, object_name, parent_name, detail) "
        "SELECT %s, %s, %s, s, n, p, d::jsonb "
        "  FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[]) "
        "       AS u(s, n, p, d) "
        "ON CONFLICT (target_server_id, database_name, object_kind, "
        "             schema_name, object_name, parent_name) DO UPDATE "
        "   SET detail = EXCLUDED.detail, snapshot_at = NOW() "
        " WHERE schema_objects.detail IS DISTINCT FROM EXCLUDED.detail",
        (target_id, database, kind, *[list(x) for x in c]))
    cur.execute(
        "DELETE FROM schema_objects so "
        " WHERE so.target_server_id = %s AND so.database_name = %s "
        "   AND so.object_kind = %s "
        "   AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[], %s::text[], %s::text[]) "
        "                          AS u(s, n, p) "
        "                    WHERE u.s = so.schema_name AND u.n = so.object_name "
        "                      AND u.p = so.parent_name)",
        (target_id, database, kind, list(c[0]), list(c[1]), list(c[2])))


def _sync_partitions(cur, target_id: int, database: str,
                     rows: list[dict] | None) -> None:
    """Diff schema_partitions for a (target, database). None (the scan failed)
    leaves the stored rows alone. Rows and bytes move every hour on a busy
    table, so a changed estimate is a write. An unchanged one is not."""
    if rows is None:
        return
    if not rows:
        cur.execute("DELETE FROM schema_partitions "
                    " WHERE target_server_id = %s AND database_name = %s",
                    (target_id, database))
        return
    seen: dict[tuple, dict] = {}
    for r in rows:
        key = (r["parent_schema"], r["parent_name"], r["schema_name"],
               str(r["partition_name"]))
        seen.setdefault(key, r)
    c = list(zip(*[(k[0], k[1], k[2], k[3],
                    r.get("partition_number"), _text(r.get("bound")),
                    r.get("row_estimate"), r.get("total_bytes"),
                    bool(r.get("is_partitioned")))
                   for k, r in seen.items()]))
    cur.execute(
        "INSERT INTO schema_partitions (target_server_id, database_name, "
        "  parent_schema, parent_name, schema_name, partition_name, "
        "  partition_number, bound, row_estimate, total_bytes, is_partitioned) "
        "SELECT %s, %s, ps, pn, s, n, num, b, re, tb, sub "
        "  FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], "
        "              %s::int[], %s::text[], %s::bigint[], %s::bigint[], "
        "              %s::boolean[]) "
        "       AS u(ps, pn, s, n, num, b, re, tb, sub) "
        "ON CONFLICT (target_server_id, database_name, parent_schema, "
        "             parent_name, schema_name, partition_name) DO UPDATE "
        "   SET partition_number = EXCLUDED.partition_number, "
        "       bound = EXCLUDED.bound, row_estimate = EXCLUDED.row_estimate, "
        "       total_bytes = EXCLUDED.total_bytes, "
        "       is_partitioned = EXCLUDED.is_partitioned, snapshot_at = NOW() "
        " WHERE (schema_partitions.partition_number, schema_partitions.bound, "
        "        schema_partitions.row_estimate, schema_partitions.total_bytes, "
        "        schema_partitions.is_partitioned) IS DISTINCT FROM "
        "       (EXCLUDED.partition_number, EXCLUDED.bound, "
        "        EXCLUDED.row_estimate, EXCLUDED.total_bytes, "
        "        EXCLUDED.is_partitioned)",
        (target_id, database, *[list(x) for x in c]))
    cur.execute(
        "DELETE FROM schema_partitions sp "
        " WHERE sp.target_server_id = %s AND sp.database_name = %s "
        "   AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[], %s::text[], "
        "                                        %s::text[], %s::text[]) "
        "                          AS u(ps, pn, s, n) "
        "                    WHERE u.ps = sp.parent_schema AND u.pn = sp.parent_name "
        "                      AND u.s = sp.schema_name AND u.n = sp.partition_name)",
        (target_id, database, list(c[0]), list(c[1]), list(c[2]), list(c[3])))


def catalog_objects(target_id: int, database: str,
                    cap: int = 2000, partition_cap: int = 5000) -> dict:
    """Sequences, triggers, types and partitions of one (target, database),
    from the bot DB only. Each list is cut at its cap, and `truncated` says
    which ones were. Ordered by schema then name, so a cut is stable."""
    out: dict = {"sequences": [], "triggers": [], "types": [], "partitions": [],
                 "truncated": {}}
    rows = db.fetch_all(
        "SELECT object_kind, schema_name, object_name, parent_name, detail "
        "  FROM schema_objects "
        " WHERE target_server_id = %s AND database_name = %s "
        " ORDER BY object_kind, schema_name, parent_name, object_name",
        (target_id, database))
    plural = {v: k for k, v in _OBJECT_KIND.items()}
    for r in rows:
        key = plural.get(r["object_kind"])
        if key is None:
            continue
        bucket = out[key]
        if len(bucket) >= cap:
            out["truncated"][key] = True
            continue
        d = r["detail"] or {}
        if isinstance(d, str):
            d = json.loads(d)
        item = {"s": r["schema_name"], "n": r["object_name"], **d}
        if key == "triggers":
            item["table"] = r["parent_name"] or None
        bucket.append(item)
    prows = db.fetch_all(
        "SELECT parent_schema, parent_name, schema_name, partition_name, "
        "       partition_number, bound, row_estimate, total_bytes, is_partitioned "
        "  FROM schema_partitions "
        " WHERE target_server_id = %s AND database_name = %s "
        " ORDER BY parent_schema, parent_name, partition_number NULLS LAST, "
        "          schema_name, partition_name "
        " LIMIT %s",
        (target_id, database, partition_cap + 1))
    if len(prows) > partition_cap:
        out["truncated"]["partitions"] = True
        prows = prows[:partition_cap]
    out["partitions"] = [
        {"ps": p["parent_schema"], "pt": p["parent_name"], "s": p["schema_name"],
         "n": p["partition_name"], "num": p["partition_number"],
         "bound": p["bound"], "rows": p["row_estimate"],
         "bytes": p["total_bytes"], "sub": bool(p["is_partitioned"])}
        for p in prows]
    return out


def partition_counts(target_id: int, database: str) -> dict[tuple[str, str], int]:
    """{(parent schema, parent name): direct partitions} from schema_partitions.
    The /schema route uses it where schema_tables has no partition_count (SQL
    Server)."""
    return {(r["parent_schema"], r["parent_name"]): r["n"]
            for r in db.fetch_all(
                "SELECT parent_schema, parent_name, count(*)::int AS n "
                "  FROM schema_partitions "
                " WHERE target_server_id = %s AND database_name = %s "
                " GROUP BY 1, 2", (target_id, database))}


def snapshot_database(target, password: str | None,
                      database: str) -> tuple[int, int]:
    """Snapshot one target database into the bot DB. Returns
    (n_tables, n_columns). Runs in a single bot-DB transaction so readers never
    see a partial catalog.

    It is a DIFF, not a rewrite. It used to delete every row for the
    (target, database) and insert the lot back each hour: 172,450,815
    `schema_columns` rows written over the life of a table that holds 156,736,
    ~3.8M a day, and the same again in dead tuples. A schema does not change
    that often -- nearly all of it replaced a row with a byte-identical copy.

    Three statements per kind now, whatever the size of the database:

      * tables upsert on their natural key, unconditionally, because
        `row_estimate` and `total_bytes` move every hour anyway and
        `snapshot_at` has to advance even when nothing else did (the freshness
        readout is `max(snapshot_at)`). One statement returns the id map that
        used to cost one round trip per table -- 2,727 of them on the largest
        database here.
      * columns upsert on `(table_id, column_name)` with `DO UPDATE ... WHERE`
        the stored row actually differs, so an unchanged column costs a read
        and no write at all. That is where the 3.8M goes.
      * anything the source no longer has is deleted by KEY, not by clearing
        the table first. Dropping a table still cascades to its columns.
    """
    engine = getattr(target, "engine", None) or "postgres"
    if engine == "athena":
        from . import athena_exec
        tables, columns = athena_exec.catalog_snapshot(
            athena_exec.config_of(target), database)
    elif engine == "mssql":
        from . import mssql_exec
        tables, columns = mssql_exec.catalog_snapshot(
            target.host, target.port, database, target.username, password)
    elif engine == "clickhouse":
        from . import clickhouse_exec
        tables, columns = clickhouse_exec.catalog_snapshot(
            target.host, target.port, database, target.username, password)
    else:
        with _connect(target, password, database) as conn:
            with conn.cursor() as cur:
                cur.execute(_TABLES_SQL)
                t_cols = [d.name for d in cur.description]
                tables = [dict(zip(t_cols, row)) for row in cur.fetchall()]
                cur.execute(_COLUMNS_SQL)
                c_cols = [d.name for d in cur.description]
                columns = [dict(zip(c_cols, row)) for row in cur.fetchall()]
    routines = _routines(target, password, database)
    # Partitions, sequences, triggers and types for the tree (migration 232).
    scans = _object_scans(target, password, database)

    with db.transaction() as cur:
        # One row per database read, so a database with no table still shows
        # in the tree (migration 233).
        cur.execute(
            "INSERT INTO schema_databases (target_server_id, database_name) "
            "VALUES (%s, %s) ON CONFLICT (target_server_id, database_name) "
            "DO UPDATE SET snapshot_at = now()", (target.id, database))
        id_by_key = _sync_tables(cur, target.id, database, tables)
        col_rows = [
            (
                id_by_key[(c["schema_name"], c["table_name"])],
                c["ordinal"], c["column_name"], c["data_type"],
                c["not_null"], c["default_expr"], c["is_pk"], c["in_index"],
                # Engines without comments (ClickHouse, Athena) send no key.
                clean_comment(c.get("comment")),
            )
            for c in columns
            if (c["schema_name"], c["table_name"]) in id_by_key
        ]
        _sync_columns(cur, list(id_by_key.values()), col_rows)
        # Same transaction as the tables: the catalog is read as one thing, so
        # it is replaced as one thing.
        _sync_routines(cur, target.id, database, routines)
        _sync_partitions(cur, target.id, database, scans.get("partitions"))
        for scan in _OBJECT_KIND:
            _sync_objects(cur, target.id, database, scan, scans.get(scan))
    return len(tables), len(col_rows)


# ---------------------------------------------------------------------------
# Refresh after a DDL request
# ---------------------------------------------------------------------------
#
# The hourly job is the only other writer of a snapshot. Without this, a table
# that a DDL request creates is missing from the tree, the autocomplete and the
# hover for up to an hour. The executor calls `refresh_after_ddl` after it
# commits a DDL-tier request as completed. The refresh reads ONE database of ONE
# target, with the RO credential, in a daemon thread. It never blocks the run
# and never raises into it.

# Engines that this refresh does not read. None today. The hourly run leaves
# ClickHouse out because a read wakes an idle service and bills compute. A DDL
# request on ClickHouse (a super-admin's) has just woken the service, so a read
# right after it costs nothing extra.
_NO_REFRESH_AFTER_DDL_ENGINES: frozenset[str] = frozenset()

# (target id, database) pairs with a refresh in progress in this process.
_refresh_lock = threading.Lock()
_refreshing: set[tuple[int, str]] = set()


def _start_thread(fn, name: str) -> None:
    """Start `fn` in a daemon thread. Tests replace this to run `fn` inline."""
    threading.Thread(target=fn, name=name, daemon=True).start()


def _ro_password(target_id: int) -> str | None:
    """The RO password of a target, or None when it has none. The same read as
    scripts/refresh_schema_catalog.py, so both refreshes use one credential."""
    from .crypto import decrypt

    row = db.fetch_one(
        "SELECT password_encrypted FROM target_servers WHERE id = %s",
        (target_id,))
    if not row or not row["password_encrypted"]:
        return None
    password = decrypt(row["password_encrypted"])
    return None if password == "PASSWORD_NOT_SET" else password


# A statement that adds, removes or renames a database. The refresh after it
# also reads the database list, so the tree shows the change without a manual
# Refresh. Matched on the text with comments and literals blanked out.
_DATABASE_DDL_RE = re.compile(
    r"\b(?:CREATE|DROP|RENAME|ATTACH|DETACH|UNDROP)\s+DATABASE\b"
    r"|\bALTER\s+DATABASE\b.*?\b(?:RENAME\s+TO|MODIFY\s+NAME)\b",
    re.IGNORECASE | re.DOTALL)


def changes_databases(sql: str | None) -> bool:
    """True when `sql` creates, drops or renames a database."""
    if not sql:
        return False
    from .query_safety import code_text
    import sqlparse
    try:
        text = "\n".join(code_text(s) for s in sqlparse.split(sql))
    except Exception:  # noqa: BLE001 — a text it cannot read: read the list
        return True
    return bool(_DATABASE_DDL_RE.search(text))


def refresh_after_ddl(request_id: int, tier: str | None,
                      target_id: int | None, database: str | None,
                      start=None, *, query: str | None = None) -> bool:
    """Start a catalog refresh of one (target, database) after a DDL request.

    Returns True when this call started a refresh. Returns False when the tier
    is not DDL, the `catalog_refresh_after_ddl` switch is off, a refresh of the
    same pair is already in progress in this process, or the input is
    incomplete. The caller must call it only after the 'completed' row is
    committed. It never raises."""
    try:
        if tier != "ddl" or not target_id or not database:
            return False
        if not cfg.get_bool("catalog_refresh_after_ddl", True):
            return False
        key = (int(target_id), database)
        with _refresh_lock:
            if key in _refreshing:
                log.info("catalog refresh after DDL request %s: target %s / %s "
                         "is already in progress, not started again",
                         request_id, target_id, database)
                return False
            _refreshing.add(key)
        try:
            (start or _start_thread)(
                lambda: _refresh_after_ddl_worker(request_id, key, query=query),
                f"catalog-refresh-{target_id}")
        except Exception:  # noqa: BLE001 — the run must not see this
            with _refresh_lock:
                _refreshing.discard(key)
            raise
        return True
    except Exception as exc:  # noqa: BLE001 — the run must not see this
        log.warning("catalog refresh after DDL request %s: target %s / %s not "
                    "started: %s", request_id, target_id, database,
                    type(exc).__name__)
        return False


def _refresh_database_list(target, password: str | None,
                           request_id: int) -> list[str]:
    """Read the target's database list after a DDL request that changed it.
    Snapshot each database that is new to the catalog, and remove the ones that
    are gone (`plan_prune` keeps its two guards). Returns the live list."""
    # Athena has no password: its listing ignores the argument.
    live = list_target_databases(target, password or "")
    held = list_snapshot_databases(target.id)
    if (target.engine or "postgres") in PRUNABLE_ENGINES:
        gone = plan_prune(held, live)
        if gone:
            prune_databases(target, gone)
    new = [d for d in live if d not in set(held)]
    for name in new:
        snapshot_database(target, password, name)
    log.info("catalog refresh after DDL request %s: target %s database list, "
             "%d new", request_id, target.id, len(new))
    return live


def _refresh_after_ddl_worker(request_id: int, key: tuple[int, str], *,
                              query: str | None = None) -> None:
    """Body of the refresh thread. Logs every failure and never raises. Logs
    only ids, names and exception types: no SQL text and no credential."""
    target_id, database = key
    try:
        from . import targets

        target = targets.get(target_id)
        # The same targets the hourly run reads: enabled, not a read replica,
        # and not an engine that the hourly run leaves out.
        if (target is None or not target.enabled
                or target.replica_of is not None
                or (target.engine or "postgres") in _NO_REFRESH_AFTER_DDL_ENGINES):
            return
        password = _ro_password(target_id)
        if password is None and engines.spec(target.engine).requires_credentials:
            log.warning("catalog refresh after DDL request %s: target %s / %s "
                        "has no RO credential, skipped",
                        request_id, target_id, database)
            return
        # A CREATE / DROP / RENAME DATABASE changes the list itself.
        live = (_refresh_database_list(target, password, request_id)
                if changes_databases(query) else None)
        # On ClickHouse a DDL may name another database (`CREATE TABLE
        # other.t`, a super-admin's). Read those too, if they still exist.
        others: list[str] = []
        if (target.engine or "postgres") == "clickhouse" and query:
            from . import ast_safety
            others = sorted(ast_safety.foreign_databases(query, database,
                                                         engine="clickhouse"))
        for name in others:
            if live is None or name in live:
                try:
                    snapshot_database(target, password, name)
                except Exception as exc:  # noqa: BLE001 — the own database still runs
                    log.warning("catalog refresh after DDL request %s: target "
                                "%s / %s failed: %s", request_id, target_id,
                                name, type(exc).__name__)
        if live is not None and database not in live:
            return
        n_tables, n_cols = snapshot_database(target, password, database)
        log.info("catalog refresh after DDL request %s: target %s / %s, "
                 "%d tables / %d columns", request_id, target_id, database,
                 n_tables, n_cols)
    except Exception as exc:  # noqa: BLE001 — a daemon thread must not die loud
        log.warning("catalog refresh after DDL request %s: target %s / %s "
                    "failed: %s", request_id, target_id, database,
                    type(exc).__name__)
    finally:
        with _refresh_lock:
            _refreshing.discard(key)


def _sync_tables(cur, target_id: int, database: str,
                 tables: list[dict]) -> dict[tuple[str, str], int]:
    """Upsert the table rows and return {(schema, table): id}, in two
    statements. Rows the source no longer has are dropped, and their columns go
    with them through the ON DELETE CASCADE."""
    if not tables:
        cur.execute("DELETE FROM schema_tables "
                    " WHERE target_server_id = %s AND database_name = %s",
                    (target_id, database))
        return {}
    cols = list(zip(*[
        (t["schema_name"], t["table_name"],
         _RELKIND_LABELS.get(t["relkind"], t["relkind"]),
         t["row_estimate"], t["total_bytes"], t["partition_count"],
         t["partition_key"],
         json.dumps(t["indexes"]) if t["indexes"] is not None else None,
         json.dumps(t["foreign_keys"]) if t["foreign_keys"] is not None else None,
         # Engines without comments (ClickHouse, Athena) send no key.
         clean_comment(t.get("comment")))
        for t in tables]))
    cur.execute(
        "INSERT INTO schema_tables (target_server_id, database_name, "
        "  schema_name, table_name, relkind, row_estimate, total_bytes, "
        "  partition_count, partition_key, indexes, foreign_keys, comment, "
        "  snapshot_at) "
        "SELECT %s, %s, s, t, k, re, tb, pc, pk, ix::jsonb, fk::jsonb, cm, NOW() "
        "  FROM unnest(%s::text[], %s::text[], %s::text[], %s::bigint[], "
        "              %s::bigint[], %s::int[], %s::text[], %s::text[], "
        "              %s::text[], %s::text[]) "
        "       AS u(s, t, k, re, tb, pc, pk, ix, fk, cm) "
        "ON CONFLICT (target_server_id, database_name, schema_name, table_name) "
        "DO UPDATE SET relkind = EXCLUDED.relkind, "
        "              row_estimate = EXCLUDED.row_estimate, "
        "              total_bytes = EXCLUDED.total_bytes, "
        "              partition_count = EXCLUDED.partition_count, "
        "              partition_key = EXCLUDED.partition_key, "
        "              indexes = EXCLUDED.indexes, "
        "              foreign_keys = EXCLUDED.foreign_keys, "
        "              comment = EXCLUDED.comment, "
        "              snapshot_at = NOW() "
        "RETURNING id, schema_name, table_name",
        (target_id, database, *[list(c) for c in cols]))
    id_by_key = {(r["schema_name"], r["table_name"]): r["id"]
                 for r in cur.fetchall()}
    cur.execute(
        "DELETE FROM schema_tables "
        " WHERE target_server_id = %s AND database_name = %s "
        "   AND id <> ALL(%s)",
        (target_id, database, list(id_by_key.values())))
    return id_by_key


def _sync_columns(cur, table_ids: list[int], col_rows: list[tuple]) -> None:
    """Upsert the column rows and drop the ones the source no longer has.

    The `WHERE` on the DO UPDATE is the whole point: without it Postgres writes
    a new row version for every column every hour even when the values are
    identical, which is the 3.8M-rows-a-day this replaced."""
    if not table_ids:
        return
    if not col_rows:
        cur.execute("DELETE FROM schema_columns WHERE table_id = ANY(%s)",
                    (table_ids,))
        return
    c = list(zip(*col_rows))
    cur.execute(
        "INSERT INTO schema_columns (table_id, ordinal, column_name, "
        "  data_type, not_null, default_expr, is_pk, in_index, comment) "
        "SELECT tid, ord, cname, dtype, nn, dflt, pk, inidx, cm "
        "  FROM unnest(%s::bigint[], %s::int[], %s::text[], %s::text[], "
        "              %s::boolean[], %s::text[], %s::boolean[], %s::boolean[], "
        "              %s::text[]) "
        "       AS u(tid, ord, cname, dtype, nn, dflt, pk, inidx, cm) "
        "ON CONFLICT (table_id, column_name) DO UPDATE "
        "   SET ordinal = EXCLUDED.ordinal, data_type = EXCLUDED.data_type, "
        "       not_null = EXCLUDED.not_null, "
        "       default_expr = EXCLUDED.default_expr, "
        "       is_pk = EXCLUDED.is_pk, in_index = EXCLUDED.in_index, "
        "       comment = EXCLUDED.comment "
        " WHERE (schema_columns.ordinal, schema_columns.data_type, "
        "        schema_columns.not_null, schema_columns.default_expr, "
        "        schema_columns.is_pk, schema_columns.in_index, "
        "        schema_columns.comment) "
        "    IS DISTINCT FROM "
        "       (EXCLUDED.ordinal, EXCLUDED.data_type, EXCLUDED.not_null, "
        "        EXCLUDED.default_expr, EXCLUDED.is_pk, EXCLUDED.in_index, "
        "        EXCLUDED.comment)",
        [list(x) for x in c])
    cur.execute(
        "DELETE FROM schema_columns sc "
        " WHERE sc.table_id = ANY(%s) "
        "   AND NOT EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::text[]) "
        "                          AS u(tid, cname) "
        "                    WHERE u.tid = sc.table_id "
        "                      AND u.cname = sc.column_name)",
        (table_ids, list(c[0]), list(c[2])))


def _sync_routines(cur, target_id: int, database: str,
                   routines: list[dict]) -> None:
    """Same diff for the routine suggestions. Overloads still collapse to one
    row (migration 091), so the first signature seen wins and the rest are
    skipped -- which is why this upserts nothing on conflict rather than
    updating: whichever overload arrived first is as good an answer as any, and
    rewriting it every hour would churn for no reader-visible difference."""
    if not routines:
        cur.execute("DELETE FROM schema_functions "
                    " WHERE target_server_id = %s AND database_name = %s",
                    (target_id, database))
        return
    seen: dict[tuple[str, str], dict] = {}
    for r in routines:
        seen.setdefault((r["schema_name"], r["routine_name"]), r)
    rows = list(seen.values())
    c = list(zip(*[(r["schema_name"], r["routine_name"], r["routine_kind"],
                    r.get("arg_signature"), r.get("returns")) for r in rows]))
    cur.execute(
        "INSERT INTO schema_functions (target_server_id, database_name, "
        "  schema_name, routine_name, routine_kind, arg_signature, returns) "
        "SELECT %s, %s, s, n, k, a, r "
        "  FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], "
        "              %s::text[]) AS u(s, n, k, a, r) "
        "ON CONFLICT (target_server_id, database_name, schema_name, "
        "             routine_name) DO UPDATE "
        "   SET routine_kind = EXCLUDED.routine_kind, "
        "       arg_signature = EXCLUDED.arg_signature, "
        "       returns = EXCLUDED.returns "
        " WHERE (schema_functions.routine_kind, schema_functions.arg_signature, "
        "        schema_functions.returns) IS DISTINCT FROM "
        "       (EXCLUDED.routine_kind, EXCLUDED.arg_signature, "
        "        EXCLUDED.returns)",
        (target_id, database, *[list(x) for x in c]))
    cur.execute(
        "DELETE FROM schema_functions sf "
        " WHERE sf.target_server_id = %s AND sf.database_name = %s "
        "   AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[], %s::text[]) "
        "                          AS u(s, n) "
        "                    WHERE u.s = sf.schema_name "
        "                      AND u.n = sf.routine_name)",
        (target_id, database, list(c[0]), list(c[1])))


def catalog_functions(target_id: int, database: str,
                      limit: int = 400) -> list[dict]:
    """Routines for one (target, database), schema-qualified.

    Ordered by schema then name so the cap, when it bites, is at least stable
    rather than whatever the planner returned that hour.
    """
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT schema_name AS s, routine_name AS n, routine_kind AS k, "
            "       arg_signature AS args, returns AS ret "
            "FROM schema_functions "
            "WHERE target_server_id = %s AND database_name = %s "
            "ORDER BY schema_name, routine_name LIMIT %s",
            (target_id, database, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def catalog_functions_map(pairs: list[tuple],
                          limit: int = 400) -> dict[tuple, list[dict]]:
    """`catalog_functions` for many (target, database) pairs in one query.

    Same order and the same per-pair cap, so a database over the limit is cut
    at the same routine the single-pair call would cut it at. For the
    connections payload, which asks about every database a reader can see and
    was doing it one round trip at a time.
    """
    if not pairs:
        return {}
    tids = sorted({int(t) for t, _ in pairs})
    dbs = sorted({d for _, d in pairs})
    wanted = {(int(t), d) for t, d in pairs}
    out: dict[tuple, list[dict]] = {}
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT target_server_id AS t, database_name AS d, "
            "       schema_name AS s, routine_name AS n, routine_kind AS k, "
            "       arg_signature AS args, returns AS ret "
            "FROM schema_functions "
            "WHERE target_server_id = ANY(%s) AND database_name = ANY(%s) "
            "ORDER BY target_server_id, database_name, schema_name, routine_name",
            (tids, dbs),
        )
        for r in cur.fetchall():
            key = (r["t"], r["d"])
            if key not in wanted:
                continue              # cross product of the two ANY lists
            bucket = out.setdefault(key, [])
            if len(bucket) >= limit:
                continue
            bucket.append({"s": r["s"], "n": r["n"], "k": r["k"],
                           "args": r["args"], "ret": r["ret"]})
    return out


# ---------- refresh health --------------------------------------------------
#
# The hourly refresh logged a warning on failure and exited 0, so a target
# whose catalog stopped updating was invisible: browse, search and the /sql
# autocomplete kept serving the last good snapshot with nothing saying it was
# old. These functions decide, per target, whether that has happened long
# enough to be worth telling somebody about.

#: A target counts as failed only when NOTHING was snapshotted. A run where one
#: database of twelve failed leaves the catalog mostly fresh, and alerting on it
#: would page forever for a single permanently-broken database — the kind of
#: alert people learn to ignore, which costs more than the gap it reports.
_FAILED_PREFIXES = ("failed", "unreachable", "skipped")


def summary_is_ok(summary: dict) -> tuple[bool, str | None]:
    """(ok, first error) for one target's per-database refresh summary.

    `ok` is True when at least one database was snapshotted. The error returned
    is the first failing entry, which is what a reader needs: on a whole-target
    failure there is only one, and on a partial failure it names the database
    that broke.
    """
    if not summary:
        return False, "no databases enumerated"
    errors = [f"{dbname}: {outcome}" for dbname, outcome in sorted(summary.items())
              if outcome.startswith(_FAILED_PREFIXES)]
    ok = any(not outcome.startswith(_FAILED_PREFIXES)
             for outcome in summary.values())
    return ok, (errors[0] if errors else None)


def refresh_verdict(ok: bool, failures: int, outstanding: bool,
                    alert_after: int) -> tuple[bool, bool]:
    """(alert, recovered) from one run's outcome. Pure — the whole decision.

    `outstanding` is whether an alert is already open for this target, and it
    is what makes the pair once-per-outage rather than once-per-run: the alert
    fires on the run that CROSSES the threshold and never again, and the
    all-clear fires on the first success after it. An hourly job with neither
    guard would send an hourly DM for as long as the outage lasted, which is
    how an alert becomes something people filter away.
    """
    alert = (not ok) and failures >= alert_after and not outstanding
    recovered = ok and outstanding
    return alert, recovered


def record_refresh(target_id: int, ok: bool, error: str | None,
                   alert_after: int) -> dict:
    """Store this run's outcome and say what the caller should announce.

    Returns {"alert": bool, "recovered": bool, "failures": int,
             "stale_hours": float | None}.

    `alert` fires once per outage, not once per run: it is True only on the run
    that crosses `alert_after` consecutive failures while no alert is
    outstanding. `recovered` is True on the first success after an alert, so
    every alert gets its all-clear and a silent recovery cannot leave somebody
    believing a target is still broken.
    """
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO schema_refresh_health AS h "
            "  (target_server_id, last_ok_at, last_attempt_at, "
            "   consecutive_failures, last_error) "
            "VALUES (%(tid)s, CASE WHEN %(ok)s THEN NOW() END, NOW(), "
            "        CASE WHEN %(ok)s THEN 0 ELSE 1 END, %(err)s) "
            "ON CONFLICT (target_server_id) DO UPDATE SET "
            "  last_ok_at = CASE WHEN %(ok)s THEN NOW() ELSE h.last_ok_at END, "
            "  last_attempt_at = NOW(), "
            "  consecutive_failures = CASE WHEN %(ok)s THEN 0 "
            "                              ELSE h.consecutive_failures + 1 END, "
            "  last_error = %(err)s "
            "RETURNING consecutive_failures, alerted_at, last_ok_at",
            {"tid": target_id, "ok": ok, "err": error})
        row = cur.fetchone()
        failures = row["consecutive_failures"]
        outstanding = row["alerted_at"] is not None

        alert, recovered = refresh_verdict(
            ok, failures, outstanding, alert_after)
        if alert:
            cur.execute("UPDATE schema_refresh_health SET alerted_at = NOW(), "
                        "       recovered_at = NULL "
                        " WHERE target_server_id = %s", (target_id,))
        elif recovered:
            # recovered_at puts the connection under "Fixed" in the daily
            # summary. It stays NULL when no summary showed the problem: the
            # admins do not read that a problem ended which nobody told them of.
            cur.execute("UPDATE schema_refresh_health SET alerted_at = NULL, "
                        "       recovered_at = CASE WHEN reported_at >= alerted_at "
                        "                           THEN NOW() END "
                        " WHERE target_server_id = %s", (target_id,))

    stale_hours = None
    if row["last_ok_at"] is not None and not ok:
        from datetime import datetime, timezone
        stale_hours = (datetime.now(timezone.utc)
                       - row["last_ok_at"]).total_seconds() / 3600
    return {"alert": alert, "recovered": recovered, "failures": failures,
            "stale_hours": stale_hours}


# ---------- browse / search (read side) -------------------------------------


def search_tables(target_id: int, database: str, pattern: str,
                  limit: int = 50) -> list[dict]:
    """Typeahead + `tables` listing. Empty pattern = biggest tables first."""
    like = f"%{pattern}%" if pattern else "%"
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT schema_name, table_name, relkind, row_estimate, "
            "       total_bytes, partition_count "
            "FROM schema_tables "
            "WHERE target_server_id = %s AND database_name = %s "
            "  AND (table_name ILIKE %s OR schema_name || '.' || table_name ILIKE %s) "
            "ORDER BY total_bytes DESC NULLS LAST, schema_name, table_name "
            "LIMIT %s",
            (target_id, database, like, like, limit),
        )
        return cur.fetchall()


def get_table(target_id: int, database: str, table_ref: str):
    """Detail for one table. `table_ref` is `table` or `schema.table`.
    Returns (table_row, columns) on a unique match, a list of candidate
    rows when ambiguous, or None when nothing matches."""
    if "." in table_ref:
        schema, name = table_ref.split(".", 1)
        where, params = (
            "schema_name = %s AND table_name = %s", (schema, name))
    else:
        where, params = ("table_name = %s", (table_ref,))
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM schema_tables "
            f"WHERE target_server_id = %s AND database_name = %s AND {where} "
            f"ORDER BY schema_name",
            (target_id, database, *params),
        )
        matches = cur.fetchall()
        if not matches:
            return None
        if len(matches) > 1:
            return matches
        trow = matches[0]
        cur.execute(
            "SELECT ordinal, column_name, data_type, not_null, default_expr, "
            "       is_pk, in_index "
            "FROM schema_columns WHERE table_id = %s ORDER BY ordinal",
            (trow["id"],),
        )
        return trow, cur.fetchall()


def find_column(pattern: str, target_ids: list[int],
                limit: int = 40) -> list[dict]:
    """Fleet-wide column search across the given (grant-filtered) targets."""
    if not target_ids:
        return []
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT t.target_server_id, t.database_name, t.schema_name, "
            "       t.table_name, c.column_name, c.data_type, t.row_estimate "
            "FROM schema_columns c JOIN schema_tables t ON t.id = c.table_id "
            "WHERE c.column_name ILIKE %s AND t.target_server_id = ANY(%s) "
            "  AND t.database_name <> ALL(%s) "
            "ORDER BY t.row_estimate DESC NULLS LAST "
            "LIMIT %s",
            (f"%{pattern}%", target_ids, list(_HIDDEN_DATABASES), limit),
        )
        return cur.fetchall()


def snapshot_info(target_id: int, database: str):
    """Latest snapshot timestamp for a (target, database), or None."""
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT max(snapshot_at) AS ts FROM schema_tables "
            "WHERE target_server_id = %s AND database_name = %s",
            (target_id, database),
        )
        row = cur.fetchone()
        return row["ts"] if row else None


# The stamp of one database's catalog: when the snapshot last ran, and a
# signature of what it holds. `snapshot_at` moves every hour for every table
# (the upsert writes it unconditionally), so it cannot tell a change. The
# signature can: it is an order-free sum of one hash per (table, column), so a
# new, dropped or renamed table or column, a changed type, a changed primary
# key or a changed NOT NULL changes it. The browser builds UPDATE keys from
# `is_pk`, so a stale key could match more than one row. A browser compares
# signatures and reloads only when they differ.
_STAMP_SQL = (
    "SELECT max(st.snapshot_at) AS ts, count(*) AS n, "
    "       coalesce(sum(hashtextextended(concat_ws(chr(31), st.schema_name, "
    "           st.table_name, st.relkind, c.column_name, c.data_type, "
    "           c.is_pk::text, c.not_null::text), 0)), 0) AS h "
    "  FROM schema_tables st "
    "  LEFT JOIN schema_columns c ON c.table_id = st.id "
    " WHERE st.target_server_id = %s AND st.database_name = %s")


def catalog_stamp(target_id: int, database: str) -> dict:
    """{"snapshotAt": datetime or None, "sig": str} for a (target, database).
    One aggregate query on the bot DB. It never reaches the target."""
    row = db.fetch_one(_STAMP_SQL, (target_id, database)) or {}
    if not row.get("n"):
        return {"snapshotAt": None, "sig": "0"}
    return {"snapshotAt": row["ts"], "sig": f"{row['n']}:{row['h']}"}


#: Engines whose database list is a plain and complete answer, so a database
#: that is missing from it is gone. ClickHouse lists `system.databases`, which
#: its RO login reads whole. Athena is read in its own way and is left alone.
PRUNABLE_ENGINES = ("postgres", "mssql", "clickhouse")


def plan_prune(catalog_databases: list[str], live_databases: list[str]) -> list[str]:
    """The databases the catalog holds that the listing no longer names. Pure.

    The listing names the databases that exist and that the login may open. A
    refresh snapshots only those. Nothing used to remove the rows of a database
    that someone dropped, so it stayed in the sidebar with its tables: a copy
    named `example_db_old` sat there for two weeks after the database
    disappeared. A database that closes to the login leaves the listing in the
    same way, and its rows go in the same way. Two guards make a wrong answer
    cost nothing:

    * An empty live list proves nothing. A login that can see no database is a
      permission problem, not a server with no database, so nothing is removed.
    * A plan that would remove EVERY database the catalog holds is refused. One
      server that really lost them all is rare, and a listing that went wrong
      without raising is not.
    """
    live = set(live_databases or [])
    if not live:
        return []
    held = sorted(set(catalog_databases or []))
    gone = [d for d in held if d not in live]
    if gone and len(gone) >= len(held):
        return []
    return gone


def prune_databases(target, databases: list[str]) -> dict:
    """Remove the catalog rows of databases that are gone or closed to the
    login, and write one audit row. One transaction keeps the audit row exact:
    it says what the transaction removed. Columns follow their tables through
    the foreign key's cascade."""
    if not databases:
        return {"tables": 0, "functions": 0}
    with db.transaction() as cur:
        cur.execute("DELETE FROM schema_tables "
                    " WHERE target_server_id = %s AND database_name = ANY(%s)",
                    (target.id, list(databases)))
        tables = cur.rowcount
        cur.execute("DELETE FROM schema_functions "
                    " WHERE target_server_id = %s AND database_name = ANY(%s)",
                    (target.id, list(databases)))
        functions = cur.rowcount
        # The tree objects of migration 232 go with the rest of the database.
        cur.execute("DELETE FROM schema_partitions "
                    " WHERE target_server_id = %s AND database_name = ANY(%s)",
                    (target.id, list(databases)))
        cur.execute("DELETE FROM schema_objects "
                    " WHERE target_server_id = %s AND database_name = ANY(%s)",
                    (target.id, list(databases)))
        cur.execute("DELETE FROM schema_databases "
                    " WHERE target_server_id = %s AND database_name = ANY(%s)",
                    (target.id, list(databases)))
        audit.log_in(cur, None, None, None, "schema_catalog_pruned",
                     {"target": target.alias, "targetId": target.id,
                      "databases": sorted(databases),
                      "tables": tables, "functions": functions,
                      "why": "these databases are gone, or the login can no "
                             "longer open them"})
    return {"tables": tables, "functions": functions}


def replicas_holding_catalog() -> list[dict]:
    """The read replicas that still hold catalog rows, with how many. Read-only.

    The hourly refresh reads the targets that people can pick, and a read
    replica is not one (`targets.list_enabled`). A target that became a replica
    after its last snapshot kept those rows for good. Nothing refreshed them and
    nothing removed them, so search could still show them."""
    rows = db.fetch_all(
        "SELECT t.id, t.alias, p.alias AS primary_alias, "
        "       (SELECT count(*) FROM schema_tables s "
        "         WHERE s.target_server_id = t.id) AS tables, "
        "       (SELECT count(*) FROM schema_functions f "
        "         WHERE f.target_server_id = t.id) AS functions "
        "  FROM target_servers t "
        "  LEFT JOIN target_servers p ON p.id = t.replica_of "
        " WHERE t.replica_of IS NOT NULL ORDER BY t.id")
    return [r for r in rows if r["tables"] or r["functions"]]


def _clear_replica(replica: dict) -> dict | None:
    """Remove one read replica's catalog rows and write one audit row, in one
    transaction, so the audit row says exactly what the transaction removed.
    Returns the counts, or None when there was nothing to remove.

    Both statements name `replica_of IS NOT NULL` themselves. A wrong id can
    never remove the rows of a target that people can pick. Columns follow their
    tables through the foreign key's cascade, so the code counts them first."""
    rid = replica["id"]
    with db.transaction() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM schema_columns c "
            "  JOIN schema_tables s ON s.id = c.table_id "
            " WHERE s.target_server_id = %s", (rid,))
        columns = cur.fetchone()["n"]
        cur.execute(
            "SELECT database_name FROM schema_tables WHERE target_server_id = %s "
            " UNION SELECT database_name FROM schema_functions "
            "        WHERE target_server_id = %s ORDER BY 1", (rid, rid))
        databases = [r["database_name"] for r in cur.fetchall()]
        cur.execute(
            "DELETE FROM schema_tables s USING target_servers t "
            " WHERE s.target_server_id = t.id AND t.id = %s "
            "   AND t.replica_of IS NOT NULL", (rid,))
        tables = cur.rowcount
        cur.execute(
            "DELETE FROM schema_databases d USING target_servers t "
            " WHERE d.target_server_id = t.id AND t.id = %s "
            "   AND t.replica_of IS NOT NULL", (rid,))
        cur.execute(
            "DELETE FROM schema_functions f USING target_servers t "
            " WHERE f.target_server_id = t.id AND t.id = %s "
            "   AND t.replica_of IS NOT NULL", (rid,))
        functions = cur.rowcount
        # The tree objects of migration 232, with the same replica guard.
        cur.execute(
            "DELETE FROM schema_partitions p USING target_servers t "
            " WHERE p.target_server_id = t.id AND t.id = %s "
            "   AND t.replica_of IS NOT NULL", (rid,))
        partitions = cur.rowcount
        cur.execute(
            "DELETE FROM schema_objects o USING target_servers t "
            " WHERE o.target_server_id = t.id AND t.id = %s "
            "   AND t.replica_of IS NOT NULL", (rid,))
        objects = cur.rowcount
        if not (tables or functions or partitions or objects):
            return None
        audit.log_in(cur, None, None, None, "schema_catalog_pruned",
                     {"target": replica["alias"], "targetId": rid,
                      "replicaOf": replica["primary_alias"],
                      "databases": databases, "tables": tables,
                      "columns": columns, "functions": functions,
                      "partitions": partitions, "objects": objects,
                      "why": "read replica: the hourly refresh skips replicas, "
                             "so these rows could only go stale"})
    return {"tables": tables, "columns": columns, "functions": functions,
            "partitions": partitions, "objects": objects}


def clear_replica_catalog() -> list[dict]:
    """Remove the catalog rows of every read replica that holds any. Returns
    one dict per replica that lost rows, with its alias and the counts.

    A replica is never snapshotted, so any row it holds is old by definition."""
    cleared = []
    for replica in replicas_holding_catalog():
        removed = _clear_replica(replica)
        if removed:
            cleared.append({"id": replica["id"], "alias": replica["alias"],
                            "primary_alias": replica["primary_alias"], **removed})
    return cleared


def list_snapshot_databases(target_id: int) -> list[str]:
    """Databases we hold a snapshot for on this target. Hidden databases
    (postgres/rdsadmin) are filtered defensively so a stale row from an
    older snapshot can never surface in a picker."""
    with db.connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT database_name FROM schema_tables "
            " WHERE target_server_id = %s AND database_name <> ALL(%s) "
            "UNION SELECT database_name FROM schema_databases "
            " WHERE target_server_id = %s AND database_name <> ALL(%s) "
            "ORDER BY database_name",
            (target_id, list(_HIDDEN_DATABASES), target_id,
             list(_HIDDEN_DATABASES)),
        )
        return [r["database_name"] for r in cur.fetchall()]


# ---------- formatting -------------------------------------------------------


def _fmt_bytes(n) -> str:
    if n is None:
        return "-"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _fmt_rows(n) -> str:
    if n is None:
        return "-"
    n = int(n)
    if n >= 1_000_000_000:
        return f"~{n / 1_000_000_000:.1f}B"
    if n >= 1_000_000:
        return f"~{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"~{n / 1_000:.1f}K"
    return f"~{n}"


def table_summary_line(t: dict) -> str:
    """One-line stats for a table row: rows, size, partitions, kind."""
    bits = []
    if t["relkind"] in ("table", "partitioned"):
        bits.append(f"{_fmt_rows(t['row_estimate'])} rows")
        bits.append(_fmt_bytes(t["total_bytes"]))
    else:
        bits.append(t["relkind"])
    if t.get("partition_count"):
        key = t.get("partition_key") or ""
        key = f" · {key.lower()}" if key else ""
        bits.append(f"{t['partition_count']} partitions{key}")
    return " · ".join(bits)


def format_columns(cols: list[dict]) -> str:
    """Aligned mono text for the columns code block: name, type, markers
    (PK / NN / idx)."""
    if not cols:
        return "(no columns)"
    name_w = min(max(len(c["column_name"]) for c in cols), 32)
    type_w = min(max(len(c["data_type"]) for c in cols), 26)
    lines = []
    for c in cols:
        marks = []
        if c["is_pk"]:
            marks.append("PK")
        if c["not_null"] and not c["is_pk"]:
            marks.append("NN")
        if c["in_index"] and not c["is_pk"]:
            marks.append("idx")
        lines.append(
            f"{c['column_name'][:name_w]:<{name_w}}  "
            f"{c['data_type'][:type_w]:<{type_w}}  "
            f"{' '.join(marks)}".rstrip()
        )
    return "\n".join(lines)


def _index_cols(index_def: str) -> str:
    """`(user_id, status)` out of a CREATE INDEX definition, best-effort."""
    m = re.search(r"USING \w+ \((.*)\)$", index_def or "")
    return f"({m.group(1)})" if m else ""


def format_indexes(indexes) -> str | None:
    """`name(cols) · name(cols)` context line; None when there are none."""
    if not indexes:
        return None
    if isinstance(indexes, str):
        indexes = json.loads(indexes)
    parts = [f"{ix['name']}{_index_cols(ix.get('def', ''))}" for ix in indexes]
    return " · ".join(parts)


def format_fks(fks) -> str | None:
    if not fks:
        return None
    if isinstance(fks, str):
        fks = json.loads(fks)
    return " · ".join(f"{fk['name']}: {fk.get('def', '')}" for fk in fks)
