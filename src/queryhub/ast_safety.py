"""Second-pass safety analysis on the SQL AST.

The regex / sqlparse layer in `query_safety.analyze()` already catches
leading-keyword bans, multi-statement traps, missing WHEREs, and
tautology patterns. This module adds an AST-aware layer using
sqlglot (PostgreSQL dialect) for things the regex layer can't see:

- Obfuscation: a query that doesn't parse cleanly is rejected. Defense
  in depth — most bypass attempts (unbalanced quotes, comment tricks,
  malformed UNION) won't parse, so a parse failure is signal.
- Dangerous Postgres-specific functions: `pg_read_file`,
  `pg_read_server_files`, `pg_ls_dir`, `lo_import`, `lo_export`,
  `dblink_*`, `pg_terminate_backend`, `pg_cancel_backend`,
  `pg_reload_conf`, `pg_promote`. These are either filesystem /
  cluster-control side channels or RCE-adjacent.
- `COPY ... TO PROGRAM` / `COPY ... FROM PROGRAM` — runs shell on the
  server. Never appropriate for an end-user query.
- Long `pg_sleep` calls — a DoS lever even on RO connections.

The bot runs this AFTER the regex pass, only when
`bot_config.ast_safety_enabled` is `on` (default). If the flag is
off the module is a no-op — easy escape hatch for an operator
chasing a false-positive.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Callable, Iterable

import sqlglot
import sqlparse
from sqlglot import exp

from . import config as cfg
from . import engines

log = logging.getLogger(__name__)


def fingerprint(sql: str, engine: str = "postgres") -> str | None:
    """Parameter-agnostic fingerprint of a query for the approval cache.

    Parse with sqlglot, replace every literal (numbers, strings,
    booleans) with a placeholder, re-serialize canonically, and hash.
    Two queries that differ only in literal VALUES — `WHERE id = 1` vs
    `WHERE id = 2` — collapse to the same fingerprint; any STRUCTURAL
    difference (an added `OR`, a different column/table, an extra IN
    element) changes it. Returns None when the SQL can't be parsed —
    no fingerprint means it can never match the cache, which is the
    safe default.

    NOTE: callers must only cache-match RO queries. For RW/DDL a literal
    change alters the real-world effect (`SET amount = 1` vs
    `SET amount = 999999`) while the fingerprint stays identical, so a
    fingerprint hit must never auto-approve a write."""
    sql = (sql or "").strip()
    if not sql:
        return None
    dialect = engines.spec(engine).sqlglot_dialect
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return None
    if tree is None:
        return None

    def _norm(node):
        if isinstance(node, (exp.Literal, exp.Boolean)):
            return exp.Placeholder()
        return node

    try:
        normalized = tree.transform(_norm)
        canonical = normalized.sql(dialect=dialect)
    except Exception:
        return None
    # Key the hash by dialect so a structurally identical query under two
    # dialects can never collide into the same approval-cache fingerprint.
    return hashlib.sha256(f"{dialect}:{canonical}".encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Approval cache, layer 1: the canonical form
# ---------------------------------------------------------------------------
#
# `fingerprint` treats two queries as the same only when they differ in
# literal values. Layer 1 also ignores differences of form that do not change
# which data the query reads:
#
#   * the number of values in an IN list
#   * comments and the case of unquoted names
#   * table alias names, when each table appears once
#   * the order and the aliases of the outer SELECT list
#   * the order of AND and OR operands
#   * the order of inner joins (an inner join is a cross join plus a filter)
#   * the outer ORDER BY
#
# The outer LIMIT stays, but its number is a placeholder, as in `fingerprint`.
# An ORDER BY or a LIMIT inside a subquery stays: there it selects rows.


def _parse_single(sql: str, dialect: str):
    """The one statement in `sql`, or None (empty, unparseable, or more than
    one statement)."""
    sql = (sql or "").strip()
    if not sql:
        return None
    try:
        trees = [t for t in sqlglot.parse(sql, read=dialect) if t is not None]
    except Exception:
        return None
    return trees[0] if len(trees) == 1 else None


def _placeholder_literals(tree):
    return tree.transform(
        lambda n: exp.Placeholder() if isinstance(n, (exp.Literal, exp.Boolean)) else n)


def _has_positional_refs(select) -> bool:
    """True when GROUP BY or ORDER BY names a SELECT-list position (`GROUP BY 1`).
    The SELECT list must then keep its order."""
    for key in ("group", "order"):
        node = select.args.get(key)
        if node is not None and any(isinstance(e, exp.Literal) or
                                    (isinstance(e, exp.Ordered) and isinstance(e.this, exp.Literal))
                                    for e in node.expressions):
            return True
    return False


def _table_key(table) -> str:
    return ".".join(p for p in (table.catalog, table.db, table.name) if p)


def _drop_table_aliases(tree) -> None:
    """Replace each table alias with the table name. Only when every table
    appears once in the whole statement, and no alias is used twice: then the
    rename cannot make two different columns look the same."""
    tables = list(tree.find_all(exp.Table))
    names = [_table_key(t) for t in tables]
    if len(set(names)) != len(names):
        return
    aliases = [a.name for a in tree.find_all(exp.TableAlias) if a.name]
    if len(set(aliases)) != len(aliases) or set(aliases) & {t.name for t in tables}:
        return
    if tree.find(exp.CTE) is not None:
        return
    rename = {}
    for t in tables:
        if t.alias:
            rename[t.alias] = t.name
            t.set("alias", None)
    if not rename:
        return
    for col in tree.find_all(exp.Column):
        if col.table in rename:
            col.set("table", exp.to_identifier(rename[col.table]))


def _flatten_inner_joins(select) -> None:
    """Rewrite `FROM a JOIN b ON x JOIN c ON y` as a sorted cross join with
    `x AND y` in WHERE. Only when every join is a plain inner join on plain
    tables: an outer join, USING, LATERAL or a derived table keeps its form."""
    joins = select.args.get("joins") or []
    from_ = select.args.get("from_")
    if not joins or from_ is None or not isinstance(from_.this, exp.Table):
        return
    conds = []
    tables = [from_.this]
    for j in joins:
        if (j.side or (j.kind or "").upper() not in ("", "INNER") or j.args.get("using")
                or j.args.get("method") or not isinstance(j.this, exp.Table)
                or j.args.get("on") is None):
            return
        tables.append(j.this)
        conds.append(j.args["on"])
    tables.sort(key=lambda t: t.sql())
    where = select.args.get("where")
    parts = ([where.this] if where is not None else []) + conds
    select.set("from_", exp.From(this=tables[0].copy()))
    select.set("joins", [exp.Join(this=t.copy(), kind="CROSS") for t in tables[1:]])
    select.set("where", exp.Where(this=exp.and_(*[p.copy() for p in parts])))


def _flat(node, cls):
    if isinstance(node, cls):
        return _flat(node.left, cls) + _flat(node.right, cls)
    if isinstance(node, exp.Paren) and isinstance(node.this, cls):
        return _flat(node.this, cls)
    return [node]


def _sort_connectors(tree):
    """Sort the operands of every AND and OR chain. Deepest chains first, so
    an outer chain sorts on operands that are already canonical."""
    chains = [n for n in tree.find_all(exp.And, exp.Or)
              if not isinstance(n.parent, type(n))
              and not (isinstance(n.parent, exp.Paren)
                       and isinstance(n.parent.parent, type(n)))]
    chains.sort(key=lambda n: -n.depth)
    for node in chains:
        cls = type(node)
        parts = sorted((p.copy() for p in _flat(node, cls)), key=lambda e: e.sql())
        new = parts[0]
        for p in parts[1:]:
            new = cls(this=new, expression=p)
        if node is tree:
            tree = new
        else:
            node.replace(new)
    return tree


def canonical_fingerprint(sql: str, engine: str = "postgres") -> str | None:
    """Layer 1 of the approval cache: a fingerprint that ignores differences of
    form (see the list above). None when the SQL does not parse to exactly one
    statement. Like `fingerprint`, callers must match RO queries only."""
    dialect = engines.spec(engine).sqlglot_dialect
    tree = _parse_single(sql, dialect)
    if tree is None:
        return None
    try:
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        tree = normalize_identifiers(tree, dialect=dialect)
        # Positions in GROUP BY / ORDER BY are literals: read them before the
        # literals become placeholders.
        keep_order = isinstance(tree, exp.Select) and _has_positional_refs(tree)
        tree = _placeholder_literals(tree)
        for node in list(tree.find_all(exp.In)):
            values = node.args.get("expressions")
            if values and all(isinstance(v, exp.Placeholder) for v in values):
                node.set("expressions", [exp.Placeholder()])
        _drop_table_aliases(tree)
        for select in list(tree.find_all(exp.Select)):
            _flatten_inner_joins(select)
        if isinstance(tree, (exp.Select, exp.SetOperation)):
            tree.set("order", None)
        if isinstance(tree, exp.Select) and not keep_order:
            projections = [e.this if isinstance(e, exp.Alias) else e
                           for e in tree.expressions]
            projections.sort(key=lambda e: e.sql())
            tree.set("expressions", projections)
        tree = _sort_connectors(tree)
        canonical = tree.sql(dialect=dialect, comments=False)
    except Exception:
        log.debug("canonical_fingerprint failed", exc_info=True)
        return None
    return hashlib.sha256(f"k1:{dialect}:{canonical}".encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Approval cache, layer 2: the column footprint
# ---------------------------------------------------------------------------
#
# The footprint lists each (table, column, use) that a query reads. The use is
#   raw     the column value is in the result
#   agg     the column is in the result only inside an aggregate
#   filter  the column is only in WHERE, JOIN, GROUP BY, HAVING or ORDER BY
# A query is covered when earlier approved queries together read each of its
# columns at the same use or a higher one (raw > agg > filter).
#
# Only a plain SELECT gets a complete footprint: no subquery, no CTE, no set
# operation, no table function. Any other query, and any column whose table is
# not certain, makes the footprint incomplete. An incomplete footprint can
# still add its known columns to the pool, but it can never be covered.

FOOTPRINT_RANK = {"raw": 3, "agg": 2, "filter": 1}


def _projection_use(col, root) -> str | None:
    """raw / agg when `col` is inside a SELECT-list item of `root`, else None.
    An aggregate inside a window function returns a value per row: raw."""
    in_agg = False
    node, parent = col, col.parent
    while parent is not None:
        if isinstance(node, exp.AggFunc) and not isinstance(parent, exp.Window):
            in_agg = True
        if isinstance(node, exp.Window):
            in_agg = False
        if parent is root:
            if node in root.expressions:
                return "agg" if in_agg else "raw"
            return None
        node, parent = parent, parent.parent
    return None


def footprint(sql: str, engine: str = "postgres") -> dict | None:
    """The column footprint of one statement:

        {"v": 1, "complete": bool, "tables": [...], "cols": [[table, column, use], ...]}

    `column` is `*` for `SELECT *` or `t.*`. None when the SQL does not parse
    to one statement or when no table can be named."""
    dialect = engines.spec(engine).sqlglot_dialect
    tree = _parse_single(sql, dialect)
    if tree is None:
        return None
    try:
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        tree = normalize_identifiers(tree, dialect=dialect)
        complete = (isinstance(tree, exp.Select)
                    and tree.find(exp.Subquery, exp.CTE, exp.SetOperation,
                                  exp.Unnest, exp.Lateral) is None
                    and sum(1 for _ in tree.find_all(exp.Select)) == 1)
        tables: dict[str, str] = {}      # alias or name -> table key
        for t in tree.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier):
                complete = False         # a table function
                continue
            key = _table_key(t)
            ref = t.alias or t.name
            if ref in tables and tables[ref] != key:
                complete = False
            tables[ref] = key
        if not tables:
            return None
        single = next(iter(set(tables.values()))) if len(set(tables.values())) == 1 else None
        # ORDER BY may name a SELECT-list alias. That is not a table column.
        out_names = ({e.alias for e in tree.expressions if isinstance(e, exp.Alias)}
                     if isinstance(tree, exp.Select) else set())
        cols: set[tuple[str, str, str]] = set()
        for col in tree.find_all(exp.Column):
            if isinstance(col.this, exp.Star):
                continue                 # `t.*`, handled with the stars below
            if (not col.table and col.name in out_names
                    and col.find_ancestor(exp.Order) is not None):
                continue
            table = tables.get(col.table) if col.table else single
            if table is None:
                complete = False
                continue
            use = _projection_use(col, tree) if isinstance(tree, exp.Select) else None
            cols.add((table, col.name, use or "filter"))
        if isinstance(tree, exp.Select):
            for item in tree.expressions:
                star = item if isinstance(item, exp.Star) else (
                    item if isinstance(item, exp.Column) and isinstance(item.this, exp.Star)
                    else None)
                if star is None:
                    continue
                if isinstance(star, exp.Column) and star.table:
                    table = tables.get(star.table)
                    if table is None:
                        complete = False
                        continue
                    cols.add((table, "*", "raw"))
                else:
                    for table in set(tables.values()):
                        cols.add((table, "*", "raw"))
    except Exception:
        log.debug("footprint failed", exc_info=True)
        return None
    return {"v": 1, "complete": bool(complete),
            "tables": sorted(set(tables.values())),
            "cols": sorted([list(c) for c in cols])}


def footprint_covered(new: dict, pool: list[tuple[int, dict]]) -> list[int] | None:
    """The ids of the pool requests that together cover `new`, or None when
    the pool does not cover it. `pool` is (request id, footprint) pairs, newest
    first. Covered means: `new` is complete, every table of `new` is in the
    pool, and every column of `new` is read in the pool at the same use or a
    higher one. A `*` in the pool covers every raw column of that table."""
    if not new or not new.get("complete") or not new.get("cols"):
        return None
    best: dict[tuple[str, str], tuple[int, int]] = {}   # (table, col) -> (rank, id)
    stars: dict[str, int] = {}
    pool_tables: set[str] = set()
    for rid, fp in pool:
        if not isinstance(fp, dict):
            continue
        pool_tables.update(fp.get("tables") or [])
        for table, col, use in fp.get("cols") or []:
            rank = FOOTPRINT_RANK.get(use, 0)
            if col == "*":
                stars.setdefault(table, rid)
            if rank > best.get((table, col), (0, 0))[0]:
                best[(table, col)] = (rank, rid)
    if not set(new.get("tables") or []) <= pool_tables:
        return None
    used: list[int] = []
    for table, col, use in new["cols"]:
        need = FOOTPRINT_RANK.get(use)
        if need is None:
            return None
        rank, rid = best.get((table, col), (0, 0))
        if rank < need and col != "*" and table in stars:
            rank, rid = FOOTPRINT_RANK["raw"], stars[table]
        if rank < need:
            return None
        if rid not in used:
            used.append(rid)
    return used


# Functions that run a text as SQL. Every check here reads the SQL of the request,
# and that text is not part of it: it can come from format() or a column. Measured
# on PostgreSQL 17 (2026-12-23): in a READ ONLY transaction, query_to_xml ran
# a pg_drop_replication_slot call that the name check refuses. The text also
# reads a masked column with no column name in the request. table_to_xml and its
# family take a table or a schema by name and have the same effect on the mask.
# A super-admin keeps them: a DO block does the same, and it is allowed there.
SQL_TEXT_FUNCS = frozenset({
    "query_to_xml", "query_to_xmlschema", "query_to_xml_and_xmlschema",
    "cursor_to_xml", "cursor_to_xmlschema",
    "table_to_xml", "table_to_xml_and_xmlschema",
    "schema_to_xml", "schema_to_xml_and_xmlschema",
    "database_to_xml", "database_to_xml_and_xmlschema",
    "ts_stat", "ts_rewrite",
    # tablefunc and xml2
    "crosstab", "crosstabn", "crosstab2", "crosstab3", "crosstab4",
    "connectby", "xpath_table",
})

# Cloud and scheduler extensions that reach outside the query: an S3 export or
# import, a Lambda call, a pg_cron job that runs a text as SQL later. A
# super-admin keeps them, as for SQL_TEXT_FUNCS. EXTENSION_REACH_SCHEMAS
# refuses each call with one of these schemas in front (`cron.schedule`,
# `aws_lambda.invoke`): those function names are too common to refuse bare.
EXTENSION_REACH_FUNCS = frozenset({
    "query_export_to_s3", "table_import_from_s3", "schedule_in_database",
})
EXTENSION_REACH_SCHEMAS = frozenset({"aws_s3", "aws_lambda", "cron"})

# Function names the bot should never let through, regardless of who
# submitted or which tier they're at. Case-insensitive match against
# sqlglot's resolved function name (`anonymous` Functions carry the
# raw name in their `this` arg; built-in functions get their own
# Expression subclass and we match by the `key` / `sql_name`).
_DANGEROUS_FUNCS = frozenset(name.lower() for name in {
    # Filesystem / large-object I/O
    "pg_read_file",
    "pg_read_binary_file",
    "pg_read_server_files",
    "pg_ls_dir",
    "pg_stat_file",
    "lo_import",
    "lo_export",
    "lo_from_bytea",
    "lo_put",
    "lo_get",
    "lo_unlink",
    # Cluster control
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_rotate_logfile",
    "pg_promote",
    # Remote SQL execution (often used to bypass our local checks)
    "dblink",
    "dblink_connect",
    "dblink_connect_u",
    "dblink_exec",
    "dblink_open",
    # Replication-slot fiddling
    "pg_create_logical_replication_slot",
    "pg_create_physical_replication_slot",
    "pg_drop_replication_slot",
    # They read the changes of a slot as rows, with no mask. The two `get`
    # forms also consume the changes, and a CDC reader then loses them.
    "pg_logical_slot_get_changes",
    "pg_logical_slot_get_binary_changes",
    "pg_logical_slot_peek_changes",
    "pg_logical_slot_peek_binary_changes",
    "pg_replication_slot_advance",
} | SQL_TEXT_FUNCS | EXTENSION_REACH_FUNCS)

# Max permissible argument (in seconds) for pg_sleep / pg_sleep_for /
# pg_sleep_until. Anything above this is treated as a DoS lever; the
# bot blocks it even on RO since the connection holds for that long.
_PG_SLEEP_MAX_SECONDS = 10


def is_enabled(engine: str = "postgres") -> bool:
    """Honor the bot_config kill-switch so an operator can disable this module
    without a redeploy when chasing a false positive — EXCEPT on engines where
    it is the only defense.

    On PostgreSQL this module is genuinely a second opinion: the leading-keyword
    allow-list, the WHERE-required and tautology guards, the statement-count
    cross-check and `default_transaction_read_only` all still apply with it off.
    On SQL Server it is the ONLY thing that blocks semicolon-free T-SQL batch
    smuggling, OPENROWSET and linked-server references, so honoring an "off"
    there turns a false-positive escape hatch into a full bypass — reachable
    with one click in the web config panel. The switch is therefore ignored for
    non-Postgres engines."""
    if (engine or "postgres").lower() != "postgres":
        return True
    val = (cfg.get_setting("ast_safety_enabled", "on") or "on").strip().lower()
    return val in {"on", "true", "yes", "1"}


# Ending or cancelling a server session: DataGrip's "Terminate", SSMS's "Kill
# process". Refused like the rest of _DANGEROUS_FUNCS, except for a
# super-admin (operator request, 2026-09-26), for whom query_safety asks first
# and runs the statement as the elevated role. A tier login can signal only
# the sessions of its own login, unless it holds pg_signal_backend. The
# elevated role can signal other sessions.
# A replication slot drop is in the same set (operator request, 2026-12-18):
# a super-admin asks first and the elevated role runs it.
# Server control joined on 2026-12-19 (operator: a super-admin does what a
# desktop client does): reload the configuration, rotate the log file, create
# a replication slot. The server still checks the elevated role's rights.
# Still refused for everyone: file and large-object I/O (outside SQL), dblink
# (SQL that runs on another server, outside this target's audit) and
# pg_promote (a failover of the whole server).
SESSION_CONTROL_FUNCS = frozenset({"pg_terminate_backend", "pg_cancel_backend",
                                   "pg_drop_replication_slot",
                                   "pg_reload_conf", "pg_rotate_logfile",
                                   "pg_create_logical_replication_slot",
                                   "pg_create_physical_replication_slot"})


def session_control_calls(sql: str, engine: str = "postgres") -> set[str]:
    """The session-control functions a statement calls. Empty when it calls
    none, or when it does not parse (check() refuses that on its own). The
    query of a cursor and the statement of a PREPARE count."""
    try:
        statements = sqlglot.parse(parse_form(sql, engine),
                                   read=engines.spec(engine).sqlglot_dialect)
    except Exception:
        return set()
    found: set[str] = set()
    for stmt in statements:
        if isinstance(stmt, exp.Expression):
            found |= _function_names(stmt) & SESSION_CONTROL_FUNCS
    return found


#: Functions that change a sequence. They read like a SELECT and they write.
#: `nextval` consumes a value and `setval` moves the counter, so a statement
#: that calls either is a write and needs the write tier. `currval` and `lastval`
#: only read session state and are not listed.
SEQUENCE_WRITE_FUNCS = frozenset({"setval", "nextval"})


def sequence_write_calls(sql: str, engine: str = "postgres") -> set[str]:
    """The sequence-writing functions a statement calls. Empty when it calls
    none, or when it does not parse (check() refuses that on its own). The
    query of a cursor and the statement of a PREPARE count."""
    try:
        statements = sqlglot.parse(parse_form(sql, engine),
                                   read=engines.spec(engine).sqlglot_dialect)
    except Exception:
        return set()
    found: set[str] = set()
    for stmt in statements:
        if isinstance(stmt, exp.Expression):
            found |= _function_names(stmt) & SEQUENCE_WRITE_FUNCS
    return found


# ClickHouse keeps its metadata in these databases. A query may read them from
# any database: they describe the server, they hold no application data.
CLICKHOUSE_META_DATABASES = frozenset({"system", "information_schema"})


def foreign_databases(sql: str, database: str,
                      engine: str = "postgres") -> set[str]:
    """The databases other than `database` that a ClickHouse query names.

    On ClickHouse a two-part name (`db.table`) reads another database on the
    same server. The grant, the auto-approve rule and the owner approval are
    checked for the database the request names. So a two-part name to another
    database goes around all three. The metadata databases do not count.

    Other engines return an empty set: there a two-part name is
    schema.object, and `check()` refuses a three-part name on its own.
    A query that does not parse also returns an empty set, because `check()`
    refuses it.
    """
    if engine != "clickhouse":
        return set()
    try:
        statements = sqlglot.parse(sql, read=engines.spec(engine).sqlglot_dialect)
    except Exception:
        return set()
    own = (database or "").lower()
    found: set[str] = set()
    for stmt in statements:
        if not isinstance(stmt, exp.Expression):
            continue
        for tbl in stmt.find_all(exp.Table):
            name = (tbl.db or "").strip()
            if not name:
                continue
            low = name.lower()
            if low == own or low in CLICKHOUSE_META_DATABASES:
                continue
            found.add(name)
    return found


def check(sql: str, engine: str = "postgres", unrestricted: bool = False,
          sql_text: bool = False) -> list[str]:
    """Return a list of human-facing blocker messages for the query.
    Empty list = clean. The caller appends these onto its own
    `report.blockers`. `engine` selects the sqlglot dialect and unions the
    engine's dangerous-function set onto the Postgres one.

    `sql_text` lets SQL_TEXT_FUNCS through and nothing else: the statement
    inside a super-admin's EXPLAIN.

    `unrestricted` (the super-admin path) lets SQL_TEXT_FUNCS and
    SESSION_CONTROL_FUNCS through;
    query_safety adds the confirmation and the tier. Everything else stays
    refused, and so does a session function an operator blocks in bot_config."""
    if not is_enabled(engine):
        return []
    sql = (sql or "").strip()
    if not sql:
        return []

    spec = engines.spec(engine)
    dialect = spec.sqlglot_dialect
    # Read-only engines get a pass that does not depend on the parser first: a
    # SETTINGS clause and the worst function names are refused even where the
    # dialect mis-parses. Comments and string literals are blanked before it
    # looks, so it cannot fire on a note or a value.
    # A super-admin on an engine with `super_admin_writes` may give a SETTINGS
    # clause (a ClickHouse CREATE TABLE often has one). The function checks
    # stay.
    allow_settings = unrestricted and spec.super_admin_writes
    # A ClickHouse super-admin may also call the table functions, dictionary
    # reads and other blocked functions, except CH_SUPER_STILL_BLOCKED
    # (operator, 2026-12-19). query_safety runs them at the ddl tier.
    ch_super = allow_settings
    if spec.read_only:
        lexical = _read_only_lexical_block(sql, allow_settings=allow_settings,
                                           super_admin=ch_super)
        if lexical:
            return lexical
    # sqlglot cannot parse a few ClickHouse statements a super-admin may run.
    # The AST pass reads them in an equal form that it can parse.
    parse_sql = _clickhouse_parse_form(sql) if allow_settings else sql
    # sqlglot cannot parse REASSIGN OWNED either, nor a few other statements
    # that a super-admin may run (_OPAQUE_BY_ENGINE). The AST pass reads an
    # equal form of each.
    if unrestricted and spec.name in _OPAQUE_BY_ENGINE:
        opaque = opaque_blockers(parse_sql, spec.name)
        if opaque:
            return opaque
        parse_sql = parse_form(parse_sql, spec.name)
    try:
        statements = sqlglot.parse(parse_sql, read=dialect)
    except sqlglot.errors.SqlglotError as e:
        # Fail closed: anything that doesn't parse cleanly under this engine's
        # syntax is suspicious. Most obfuscation bypasses fall here.
        #
        # SqlglotError, not ParseError. `TokenError` is a SIBLING of ParseError,
        # not a subclass, so catching ParseError alone let every unbalanced quote
        # escape as a 500 — the tokenizer raises before a parse is ever
        # attempted. A user pasted a CASE arm whose string literal had been
        # truncated mid-line and got "internal error" from a check whose message
        # already said "stray quotes". The intent was right and the except clause
        # was one level too narrow.
        log.info("ast_safety: %s (engine=%s), blocking. %s",
                 type(e).__name__, engine, e)
        return [
            f"QueryHub could not parse this query as standard {dialect} SQL. "
            "Check for stray quotes, unbalanced parentheses or non-standard "
            "syntax. If the syntax is intentional, ask the DBA team to disable "
            "bot_config.ast_safety_enabled for this run."
        ]
    except Exception:
        # Backstop for the same failure in a shape this sqlglot does not have
        # yet. A parser is a moving dependency and this one is on the submit
        # path: an exception class we have never seen must still refuse the
        # query rather than reach the user as an unhandled error.
        log.exception("ast_safety: unexpected parser failure (engine=%s), "
                      "blocking", engine)
        return [
            f"QueryHub could not parse this query as standard {dialect} SQL. "
            "Check for stray quotes, unbalanced parentheses or non-standard "
            "syntax."
        ]

    # PostgreSQL only: query_safety routes the call to the elevated role there,
    # and on another engine the name is not a session control at all.
    super_pg = unrestricted and spec.name == "postgres"
    builtin = (_DANGEROUS_FUNCS - SESSION_CONTROL_FUNCS - SQL_TEXT_FUNCS
               - EXTENSION_REACH_FUNCS if super_pg else _DANGEROUS_FUNCS)
    reach_schemas = (frozenset() if super_pg or spec.name != "postgres"
                     else EXTENSION_REACH_SCHEMAS)
    engine_blocked = (spec.blocked_functions & CH_SUPER_STILL_BLOCKED if ch_super
                      else spec.blocked_functions)
    if sql_text:
        builtin -= SQL_TEXT_FUNCS
    blocked_funcs = builtin | engine_blocked | _config_blocked(engine)
    blockers: list[str] = []
    for stmt in statements:
        if stmt is None:
            continue
        # sqlglot keeps the rest of a Command as text and does not look inside
        # it. For a statement that only a super-admin may run, that text must
        # not reach the server unchecked.
        if (unrestricted and isinstance(stmt, exp.Command)
                and str(stmt.this).upper() in _OPAQUE_BY_ENGINE.get(spec.name, {})):
            blockers.append(f"QueryHub cannot check this {str(stmt.this).upper()} "
                            f"statement.")
            continue
        blockers.extend(_check_stmt(stmt, blocked_funcs, dialect,
                                    block_catalog_refs=spec.block_catalog_refs,
                                    blocked_schemas=spec.blocked_schemas,
                                    blocked_func_schemas=reach_schemas,
                                    # A SQL Server super-admin may USE another
                                    # database, so a 3-part name is the same
                                    # reach. A linked server stays refused.
                                    allow_other_database=(
                                        unrestricted and spec.name == "mssql")))
        if spec.read_only:
            blockers.extend(_check_read_only_engine(
                stmt, spec, allow_settings=allow_settings, super_admin=ch_super))
    return blockers


def _config_blocked(engine: str) -> frozenset:
    """Extra function names an operator blocks at runtime, from bot_config
    `<engine>_blocked_functions` (comma separated). Tightening only: it adds
    to what the code blocks and cannot re-enable anything."""
    try:
        value = cfg.get_setting(f"{engine}_blocked_functions", "")
    except Exception:
        return frozenset()
    return frozenset(p.strip().lower() for p in (value or "").split(",") if p.strip())


# Run on SQL with comments and string literals blanked out.
_SETTINGS_RE = re.compile(r"\bSETTINGS\s+[\w`\"]+\s*=", re.IGNORECASE)
_HIGH_SEVERITY_RE = re.compile(
    r"\b(url|urlcluster|s3|s3cluster|gcs|hdfs|hdfscluster|remote|remotesecure"
    r"|cluster|clusterallreplicas|file|filecluster|executable|mysql|postgresql"
    r"|jdbc|odbc|mongodb|redis|sqlite|joinget|dictget\w*|addresstoline\w*"
    r"|addresstosymbol|demangle)\s*\(", re.IGNORECASE)


# ClickHouse statements that sqlglot does not parse, and the form the AST pass
# reads instead. KILL keeps its WHERE condition, so the function checks still
# see it. The other three name one object and call nothing.
_CH_KILL_RE = re.compile(
    r"^\s*KILL\s+(?:QUERY|MUTATION)\s+(?:ON\s+CLUSTER\s+\S+\s+)?WHERE\s+(?P<cond>.*?)"
    r"(?:\s+(?:SYNC|ASYNC|TEST))?\s*;?\s*$", re.IGNORECASE | re.DOTALL)
_CH_NAME_ONLY_RE = re.compile(
    r"^\s*(?:EXISTS|CHECK\s+TABLE|UNDROP\s+TABLE)\s+[\w.`\"]+(?:\s+[\w.`\"' ]*)?;?\s*$",
    re.IGNORECASE | re.DOTALL)


_PG_ROLE = r'(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")'
_PG_REASSIGN_RE = re.compile(
    rf"^\s*REASSIGN\s+OWNED\s+BY\s+{_PG_ROLE}(?:\s*,\s*{_PG_ROLE})*"
    rf"\s+TO\s+{_PG_ROLE}\s*;?\s*$",
    re.IGNORECASE)


# SECURITY LABEL [FOR provider] ON <object> IS '<label>' | NULL. sqlglot
# cannot parse it. The object part holds no quote and no semicolon, so no call
# and no second statement can hide in it.
_PG_SECURITY_LABEL_RE = re.compile(
    r"""^\s*SECURITY\s+LABEL\s+(?:FOR\s+(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")\s+)?"""
    r"""ON\s+[^;']+?\s+IS\s+(?:'(?:[^']|'')*'|NULL)\s*;?\s*$""",
    re.IGNORECASE)


# LOCK [TABLE] [ONLY] <name>[*] [, ...] [IN <mode> MODE] [NOWAIT]. sqlglot
# cannot parse it. Only table names and the lock mode words match.
_PG_TABLE_NAME = r"""(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")(?:\.(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")){0,2}\s*\*?"""
_PG_LOCK_RE = re.compile(
    rf"^\s*LOCK\s+(?:TABLE\s+)?(?:ONLY\s+)?{_PG_TABLE_NAME}"
    rf"(?:\s*,\s*(?:ONLY\s+)?{_PG_TABLE_NAME})*"
    r"(?:\s+IN\s+(?:ACCESS\s+SHARE|ROW\s+SHARE|ROW\s+EXCLUSIVE"
    r"|SHARE\s+UPDATE\s+EXCLUSIVE|SHARE\s+ROW\s+EXCLUSIVE|SHARE|EXCLUSIVE"
    r"|ACCESS\s+EXCLUSIVE)\s+MODE)?(?:\s+NOWAIT)?\s*;?\s*$",
    re.IGNORECASE)


# Statements that sqlglot cannot parse, or reads as a Command and does not
# look inside. A super-admin may run them. Each one must match its regex, and
# the AST pass reads an equal form instead. A statement that starts with one of
# these words and does not match is refused. Do not leave it to a parse error:
# sqlglot 30.41 reads a postgres LOCK as a Command and keeps the rest of the
# statement as text that the AST pass never looks at.
@dataclass(frozen=True)
class _Opaque:
    pattern: re.Pattern
    message: str
    # The form that the AST pass reads. Default: `SELECT 1`, for a statement
    # whose regex leaves no room for a call.
    form: Callable[[re.Match], str] = lambda m: "SELECT 1"
    # The statements the rule applies to. Default: each statement that starts
    # with the word.
    applies: re.Pattern | None = None


def _body_form(m: re.Match) -> str:
    """The query of a cursor or the statement of a PREPARE, as written."""
    return m.group("body")


def _select_form(group: str) -> Callable[[re.Match], str]:
    """`SELECT <group>`: the expressions of an EXECUTE, a PRINT or a SET."""
    def form(m: re.Match) -> str:
        expr = m.group(group)
        return f"SELECT {expr}" if expr and expr.strip() else "SELECT 1"
    return form


_PG_NAME = r'(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")'
_PG_END = r"\s*;?\s*$"
# A cursor direction of FETCH and MOVE.
_PG_DIRECTION = (r"(?:NEXT|PRIOR|FIRST|LAST|(?:ABSOLUTE|RELATIVE)\s+[+-]?\d+"
                 r"|[+-]?\d+|ALL|(?:FORWARD|BACKWARD)(?:\s+(?:[+-]?\d+|ALL))?)")
# The statements a PREPARE may hold, and the queries a cursor may read.
_PG_PREPARABLE = r"(?=(?:SELECT|INSERT|UPDATE|DELETE|MERGE|VALUES|WITH|TABLE)\b)"
_PG_CURSOR_QUERY = r"(?=(?:SELECT|VALUES|WITH|TABLE|\()\s*)"

_PG_OPAQUE_STATEMENTS: dict[str, _Opaque] = {
    "LOCK": _Opaque(_PG_LOCK_RE, "QueryHub cannot check this LOCK statement. "
                    "Use only table names and a lock mode in it."),
    "SECURITY": _Opaque(_PG_SECURITY_LABEL_RE, "QueryHub cannot check this "
                        "SECURITY LABEL statement. Use only an object name and "
                        "a quoted label."),
    "REASSIGN": _Opaque(_PG_REASSIGN_RE, "QueryHub cannot check this REASSIGN "
                        "OWNED statement. Use only role names in it."),
    # Savepoints, cursors, prepared statements and async messages (operator,
    # 2026-12-20). A name, a direction or a quoted payload: nothing to call.
    "SAVEPOINT": _Opaque(
        re.compile(rf"^\s*SAVEPOINT\s+{_PG_NAME}{_PG_END}", re.I),
        "QueryHub cannot check this SAVEPOINT statement. Use only a name."),
    "RELEASE": _Opaque(
        re.compile(rf"^\s*RELEASE\s+(?:SAVEPOINT\s+)?{_PG_NAME}{_PG_END}", re.I),
        "QueryHub cannot check this RELEASE statement. Use only a savepoint name."),
    "FETCH": _Opaque(
        re.compile(rf"^\s*FETCH\s+(?:{_PG_DIRECTION}\s+)?(?:(?:FROM|IN)\s+)?"
                   rf"{_PG_NAME}{_PG_END}", re.I),
        "QueryHub cannot check this FETCH statement. Use only a direction and "
        "a cursor name."),
    "MOVE": _Opaque(
        re.compile(rf"^\s*MOVE\s+(?:{_PG_DIRECTION}\s+)?(?:(?:FROM|IN)\s+)?"
                   rf"{_PG_NAME}{_PG_END}", re.I),
        "QueryHub cannot check this MOVE statement. Use only a direction and "
        "a cursor name."),
    "CLOSE": _Opaque(
        re.compile(rf"^\s*CLOSE\s+(?:{_PG_NAME}|ALL){_PG_END}", re.I),
        "QueryHub cannot check this CLOSE statement. Use only a cursor name."),
    # Not ALL: it would also remove the statements that the driver of the
    # executor prepared, and the next statement of the request would fail.
    "DEALLOCATE": _Opaque(
        re.compile(rf"^\s*DEALLOCATE\s+(?:PREPARE\s+)?(?!ALL\b){_PG_NAME}{_PG_END}",
                   re.I),
        "QueryHub cannot check this DEALLOCATE statement. Use only the name of "
        "a prepared statement. DEALLOCATE ALL is not allowed."),
    "LISTEN": _Opaque(
        re.compile(rf"^\s*LISTEN\s+{_PG_NAME}{_PG_END}", re.I),
        "QueryHub cannot check this LISTEN statement. Use only a channel name."),
    "UNLISTEN": _Opaque(
        re.compile(rf"^\s*UNLISTEN\s+(?:{_PG_NAME}|\*){_PG_END}", re.I),
        "QueryHub cannot check this UNLISTEN statement. Use only a channel name."),
    "NOTIFY": _Opaque(
        re.compile(rf"^\s*NOTIFY\s+{_PG_NAME}(?:\s*,\s*'(?:[^']|'')*')?{_PG_END}",
                   re.I),
        "QueryHub cannot check this NOTIFY statement. Use only a channel name "
        "and a quoted payload."),
    # The query of a cursor and the statement of a PREPARE go to the AST pass
    # as written, so a blocked function cannot hide in them.
    "DECLARE": _Opaque(
        re.compile(rf"^\s*DECLARE\s+{_PG_NAME}\s+(?:BINARY\s+)?"
                   r"(?:(?:ASENSITIVE|INSENSITIVE)\s+)?(?:(?:NO\s+)?SCROLL\s+)?"
                   r"CURSOR\s+(?:(?:WITH|WITHOUT)\s+HOLD\s+)?FOR\s+"
                   rf"{_PG_CURSOR_QUERY}(?P<body>.+?){_PG_END}", re.I | re.S),
        "QueryHub cannot check this DECLARE statement. Write "
        "DECLARE <name> CURSOR FOR <query>, where the query is a SELECT.",
        form=_body_form),
    "PREPARE": _Opaque(
        re.compile(rf"^\s*PREPARE\s+{_PG_NAME}\s*"
                   r"(?:\((?:[^;()']|\([^;()']*\))*\)\s*)?AS\s+"
                   rf"{_PG_PREPARABLE}(?P<body>.+?){_PG_END}", re.I | re.S),
        "QueryHub cannot check this PREPARE statement. Write "
        "PREPARE <name> AS <statement>, where the statement is a SELECT, "
        "INSERT, UPDATE, DELETE, MERGE or VALUES.",
        form=_body_form),
    "EXECUTE": _Opaque(
        re.compile(rf"^\s*EXECUTE\s+{_PG_NAME}\s*(?:\((?P<args>.*)\))?{_PG_END}",
                   re.I | re.S),
        "QueryHub cannot check this EXECUTE statement. Write "
        "EXECUTE <name> or EXECUTE <name>(<values>).",
        form=_select_form("args")),
}


_TS_NAME = r"(?:[A-Za-z_#][\w@#$]*|\[[^\]]+\])"
_TS_VAR = r"@[A-Za-z_][\w@#$]*"
_TS_STR = r"N?'(?:[^']|'')*'"
_TS_END = r"\s*;?\s*$"
# DBCC and BULK INSERT options: names, numbers and quoted strings. No
# parentheses inside, so no call can hide in them.
_TS_ARGS = rf"\((?:[^;()']|{_TS_STR})*\)"

_MSSQL_OPAQUE_STATEMENTS: dict[str, _Opaque] = {
    # Operator, 2026-12-20. BACKUP, RESTORE and SHUTDOWN stay refused.
    "DBCC": _Opaque(
        re.compile(rf"^\s*DBCC\s+[A-Za-z_]\w*\s*(?:{_TS_ARGS})?"
                   r"(?:\s*WITH\s+[A-Za-z_]\w*(?:\s*=\s*\w+)?"
                   r"(?:\s*,\s*[A-Za-z_]\w*(?:\s*=\s*\w+)?)*)?" + _TS_END, re.I),
        "QueryHub cannot check this DBCC statement. Use only names, numbers "
        "and quoted strings as its arguments."),
    "THROW": _Opaque(
        re.compile(rf"^\s*THROW(?:\s+(?:[+-]?\d+|{_TS_VAR})\s*,\s*"
                   rf"(?:{_TS_STR}|{_TS_VAR})\s*,\s*(?:\d+|{_TS_VAR}))?{_TS_END}",
                   re.I),
        "QueryHub cannot check this THROW statement. Use only numbers, a "
        "quoted message and variables."),
    "WAITFOR": _Opaque(
        re.compile(rf"^\s*WAITFOR\s+(?:DELAY|TIME)\s+(?:'[^']*'|{_TS_VAR}){_TS_END}",
                   re.I),
        "QueryHub cannot check this WAITFOR statement. Write "
        "WAITFOR DELAY '<hh:mm:ss>' or WAITFOR TIME '<hh:mm:ss>'."),
    # Two-part names at most: the target database is chosen at submit.
    "BULK": _Opaque(
        re.compile(rf"^\s*BULK\s+INSERT\s+{_TS_NAME}(?:\.{_TS_NAME})?\s+FROM\s+"
                   rf"{_TS_STR}(?:\s+WITH\s*{_TS_ARGS})?{_TS_END}", re.I),
        "QueryHub cannot check this BULK INSERT statement. Write BULK INSERT "
        "<table> FROM '<file>', with names, numbers and quoted strings as "
        "options."),
    "PRINT": _Opaque(
        re.compile(rf"^\s*PRINT\s+(?P<expr>.+?){_TS_END}", re.I | re.S),
        "QueryHub cannot check this PRINT statement.",
        form=_select_form("expr")),
    # A variable assignment. A session option has its own rule below.
    "SET": _Opaque(
        re.compile(rf"^\s*SET\s+{_TS_VAR}\s*[-+*/%&|^]?=\s*(?P<expr>.+?){_TS_END}",
                   re.I | re.S),
        "QueryHub cannot check this SET statement. Write SET @<variable> = "
        "<value>.",
        form=_select_form("expr"),
        applies=re.compile(rf"^\s*SET\s+{_TS_VAR}", re.I)),
    # Session options (operator, 2026-12-20): names, numbers and one quoted
    # value. No parentheses, so no call can hide in them.
    "SET ": _Opaque(
        re.compile(rf"^\s*SET\s+(?!@)[^();'@]*(?:{_TS_STR}|@\w+)?[^();'@]*{_TS_END}",
                   re.I),
        "QueryHub cannot check this SET statement. Use only option names, "
        "ON, OFF, numbers and one quoted value."),
    "SAVE": _Opaque(
        re.compile(rf"^\s*SAVE\s+TRAN(?:SACTION)?\s+(?:{_TS_NAME}|{_TS_VAR}){_TS_END}",
                   re.I),
        "QueryHub cannot check this SAVE TRANSACTION statement. Use only a "
        "savepoint name."),
    "USE": _Opaque(
        re.compile(rf"^\s*USE\s+{_TS_NAME}{_TS_END}", re.I),
        "QueryHub cannot check this USE statement. Use only a database name."),
    "RECONFIGURE": _Opaque(
        re.compile(rf"^\s*RECONFIGURE(?:\s+WITH\s+OVERRIDE)?{_TS_END}", re.I),
        "QueryHub cannot check this RECONFIGURE statement."),
    "RAISERROR": _Opaque(
        re.compile(rf"^\s*RAISERROR\s*\((?P<args>.+)\)"
                   r"(?:\s+WITH\s+(?:LOG|NOWAIT|SETERROR)(?:\s*,\s*(?:LOG|NOWAIT|SETERROR))*)?"
                   + _TS_END, re.I | re.S),
        "QueryHub cannot check this RAISERROR statement.",
        form=_select_form("args")),
    # A cursor. sqlglot reads any other DECLARE on its own.
    "DECLARE": _Opaque(
        re.compile(rf"^\s*DECLARE\s+{_TS_NAME}\s+(?:(?:INSENSITIVE|SCROLL)\s+)*"
                   r"CURSOR(?:\s+(?:LOCAL|GLOBAL|FORWARD_ONLY|SCROLL|STATIC|KEYSET"
                   r"|DYNAMIC|FAST_FORWARD|READ_ONLY|SCROLL_LOCKS|OPTIMISTIC"
                   r"|TYPE_WARNING))*\s+FOR\s+(?=(?:SELECT|WITH)\b)(?P<body>.+?)"
                   r"(?:\s+FOR\s+(?:READ\s+ONLY|UPDATE(?:\s+OF\s+[\w\s,\[\]]+)?))?"
                   + _TS_END, re.I | re.S),
        "QueryHub cannot check this cursor. Write DECLARE <name> CURSOR FOR "
        "<query>, where the query is a SELECT.",
        form=_body_form,
        applies=re.compile(rf"^\s*DECLARE\s+{_TS_NAME}\s+(?:(?:INSENSITIVE|SCROLL)\s+)*"
                           r"CURSOR\b", re.I)),
    "OPEN": _Opaque(
        re.compile(rf"^\s*OPEN\s+(?:GLOBAL\s+)?(?:{_TS_NAME}|{_TS_VAR}){_TS_END}", re.I),
        "QueryHub cannot check this OPEN statement. Use only a cursor name."),
    "CLOSE": _Opaque(
        re.compile(rf"^\s*CLOSE\s+(?:GLOBAL\s+)?(?:{_TS_NAME}|{_TS_VAR}){_TS_END}", re.I),
        "QueryHub cannot check this CLOSE statement. Use only a cursor name."),
    "DEALLOCATE": _Opaque(
        re.compile(rf"^\s*DEALLOCATE\s+(?:GLOBAL\s+)?(?:{_TS_NAME}|{_TS_VAR}){_TS_END}",
                   re.I),
        "QueryHub cannot check this DEALLOCATE statement. Use only a cursor name."),
    "FETCH": _Opaque(
        re.compile(rf"^\s*FETCH\s+(?:(?:NEXT|PRIOR|FIRST|LAST|(?:ABSOLUTE|RELATIVE)"
                   rf"\s+(?:[+-]?\d+|{_TS_VAR}))\s+)?(?:FROM\s+)?(?:GLOBAL\s+)?"
                   rf"(?:{_TS_NAME}|{_TS_VAR})(?:\s+INTO\s+{_TS_VAR}"
                   rf"(?:\s*,\s*{_TS_VAR})*)?{_TS_END}", re.I),
        "QueryHub cannot check this FETCH statement. Use only a direction, a "
        "cursor name and INTO variables."),
}

_OPAQUE_BY_ENGINE = {"postgres": _PG_OPAQUE_STATEMENTS,
                     "mssql": _MSSQL_OPAQUE_STATEMENTS}


def _without_comments(part: str) -> str:
    """One statement without its comments. A comment cannot change what the
    regexes above accept."""
    parsed = sqlparse.parse(part)
    if not parsed:
        return part.strip()
    return "".join(t.value for t in parsed[0].flatten()
                   if t.ttype not in sqlparse.tokens.Comment).strip()


def _opaque_rule(part: str, engine: str) -> tuple[_Opaque | None, str]:
    """The rule of the engine for one statement, and the statement without
    comments. (None, text) when no rule applies."""
    text = _without_comments(part)
    m = re.match(r"\s*([A-Za-z]+)", text)
    word = m.group(1).upper() if m else ""
    rules = _OPAQUE_BY_ENGINE.get(engine, {})
    rule = rules.get(word)
    if rule is not None and rule.applies is not None and not rule.applies.match(text):
        # SQL Server: SET @x = ... is the variable rule, any other SET the
        # session option rule.
        rule = rules.get(word + " ")
    if rule is None:
        return None, text
    return rule, text


def opaque_blockers(sql: str, engine: str) -> list[str]:
    """One blocker for each statement that starts with a word of
    `_OPAQUE_BY_ENGINE` and does not match its regex. The check does not
    depend on the parser, so a newer sqlglot cannot open it."""
    out: list[str] = []
    for part in sqlparse.split(sql):
        rule, text = _opaque_rule(part, engine)
        if rule and not rule.pattern.match(text) and rule.message not in out:
            out.append(rule.message)
    return out


def parse_form(sql: str, engine: str) -> str:
    """`sql` with each statement of `_OPAQUE_BY_ENGINE` replaced by the form
    that the AST pass reads. Never executed: query_safety keeps the text that
    runs. Call opaque_blockers first: a statement that does not match stays as
    it is here."""
    if engine not in _OPAQUE_BY_ENGINE:
        return sql
    parts = sqlparse.split(sql)
    out, changed = [], False
    for part in parts:
        rule, text = _opaque_rule(part, engine)
        m = rule.pattern.match(text) if rule else None
        if m and rule:
            out.append(rule.form(m).strip().rstrip(";"))
            changed = True
        else:
            out.append(part.strip().rstrip(";"))
    if not changed:
        return sql
    return ";\n".join(s for s in out if s.strip())


def _postgres_opaque_blockers(sql: str) -> list[str]:
    return opaque_blockers(sql, "postgres")


def _postgres_parse_form(sql: str) -> str:
    return parse_form(sql, "postgres")


def _clickhouse_parse_form(sql: str) -> str:
    """`sql` with each statement that sqlglot cannot parse replaced by an
    equal form for the AST pass. Never executed: query_safety keeps the text
    that runs."""
    out = []
    for stmt in sqlparse.split(sql):
        m = _CH_KILL_RE.match(stmt)
        if m:
            out.append(f"SELECT 1 FROM system.processes WHERE {m.group('cond')}")
        elif _CH_NAME_ONLY_RE.match(stmt):
            out.append("SELECT 1")
        else:
            out.append(stmt.strip().rstrip(";"))
    return ";\n".join(s for s in out if s.strip())


# ClickHouse functions that a super-admin may still not call (operator,
# 2026-12-19). They reach another database server, or the server's own files
# and processes. PostgreSQL draws the same line at dblink and pg_read_file.
CH_SUPER_STILL_BLOCKED = frozenset({
    "remote", "remotesecure", "mysql", "postgresql", "jdbc", "odbc", "mongodb",
    "redis", "sqlite", "file", "filecluster", "executable",
})

# Table functions that read or write object storage or a URL. A super-admin
# is asked first: the statement text, with any key in it, stays in the audit
# trail.
CH_STORAGE_FUNCS = frozenset({
    "s3", "s3cluster", "gcs", "url", "urlcluster", "hdfs", "hdfscluster",
    "azureblobstorage", "azureblobstoragecluster", "deltalake", "iceberg", "hudi",
})


def clickhouse_elevated_calls(sql: str) -> set[str]:
    """The functions in a ClickHouse statement that only the elevated role can
    run: a table function outside the benign allow-list, a dictionary read, or
    a function on the engine's blocked list.

    Measured on ClickHouse 26.8 (2026-12-19): the read-only login has SELECT
    only, so `url()` fails with "necessary to have the grant READ ON URL". The
    ddl login with the elevated role runs it. query_safety puts such a
    statement at the ddl tier. Empty when the text does not parse: check()
    refuses that on its own."""
    spec = engines.spec("clickhouse")
    try:
        statements = sqlglot.parse(_clickhouse_parse_form(sql),
                                   read=spec.sqlglot_dialect)
    except Exception:
        return set()
    found: set[str] = set()
    for stmt in statements:
        if not isinstance(stmt, exp.Expression):
            continue
        for tbl in stmt.find_all(exp.Table):
            fn = tbl.this
            if isinstance(fn, exp.Func):
                name = (anon_name(fn) if isinstance(fn, exp.Anonymous)
                        else (fn.sql_name() or "").lower())
                if name and name not in spec.table_function_allowlist:
                    found.add(name)
        names = _function_names(stmt)
        found |= names & spec.blocked_functions
        found |= {n for n in names if n.startswith("dictget")}
    return found


def _read_only_lexical_block(sql: str, *, allow_settings: bool = False,
                             super_admin: bool = False) -> list[str]:
    from .query_safety import code_text
    text = code_text(sql)
    if not allow_settings and _SETTINGS_RE.search(text):
        return ["An inline SETTINGS clause is not allowed on a read-only "
                "target. A query-level setting could relax the target's limits."]
    # A super-admin passes everything on the list but CH_SUPER_STILL_BLOCKED.
    m = next((x for x in _HIGH_SEVERITY_RE.finditer(text)
              if not super_admin or x.group(1).lower() in CH_SUPER_STILL_BLOCKED),
             None)
    if m:
        return [f"`{m.group(1)}` is blocked on a read-only target. It reads "
                f"data from outside the database (remote, file, cluster or "
                f"dictionary access), or it runs code."]
    return []


def _check_read_only_engine(stmt: exp.Expression, spec, *,
                            allow_settings: bool = False,
                            super_admin: bool = False) -> list[str]:
    """What a read-only engine adds to the shared checks.

    * Table functions are DEFAULT-DENY: only the benign generators on
      `spec.table_function_allowlist` pass, so a table function the server
      gains later is refused until someone decides it is harmless.
    * The dictionary family is blocked by prefix, which covers the typed
      variants (`dictGetString`, `dictGetUInt64`, ...) a fixed list misses.
      readonly=1 does not stop these reads; only GRANTs do, and this is the
      in-app backstop.
    * A SETTINGS clause, again, from the parse tree.
    """
    out: list[str] = []
    for tbl in stmt.find_all(exp.Table):
        fn = tbl.this
        if not isinstance(fn, exp.Func):
            continue
        name = anon_name(fn) if isinstance(fn, exp.Anonymous) else (fn.sql_name() or "").lower()
        if super_admin and name not in CH_SUPER_STILL_BLOCKED:
            continue   # runs at the ddl tier (clickhouse_elevated_calls)
        if name and name not in spec.table_function_allowlist:
            out.append(f"Table function `{name}` is not allowed on a read-only "
                       f"target. Read a real table, or a generator such as "
                       f"`numbers`.")
    for name in sorted(_function_names(stmt)):
        if name.startswith("dictget") and not super_admin:
            out.append(f"`{name}` reads a dictionary, which is blocked on a "
                       f"read-only target.")
    if not allow_settings and any(node.args.get("settings") for node in stmt.walk()
                                  if isinstance(node, exp.Expression)):
        out.append("An inline SETTINGS clause is not allowed on a read-only "
                   "target. A query-level setting could relax the target's "
                   "limits.")
    return list(dict.fromkeys(out))


def _check_stmt(stmt: exp.Expression, blocked_funcs: frozenset = _DANGEROUS_FUNCS,
                dialect: str = "postgres",
                block_catalog_refs: bool = False,
                blocked_schemas: frozenset = frozenset(),
                allow_other_database: bool = False,
                blocked_func_schemas: frozenset = frozenset()) -> Iterable[str]:
    out: list[str] = []

    # 0a. A SELECT with no columns at all. PostgreSQL accepts `SELECT FROM users`
    # — an empty target list is legal there, verified against a live server — and
    # it is essentially always a typo where a column list or a `*` was meant.
    #
    # Left alone it is the worst kind of harmless: a real full scan of a
    # production table, capped at the row limit, producing a CSV whose header
    # line is empty and a grid that renders row numbers with no columns. Observed
    # live — `select  from users;` completed with 5000 rows and zero columns and
    # no error, and the empty grid read as the tool being broken.
    #
    # Refused at submit rather than merely warned about, because there is no
    # result it could produce that anyone wants: running it spends a scan and an
    # approval round to arrive at nothing.
    for sel in stmt.find_all(exp.Select):
        if not sel.expressions:
            out.append(
                "This SELECT lists no columns. PostgreSQL allows that and would "
                "return rows with nothing in them. Name the columns you want, "
                "or use `*`."
            )
            break

    # 0. Schemas an engine declares off-limits (EngineSpec.blocked_schemas).
    # This field existed but nothing ever read it, so a read-only engine's
    # "never touch these" list was decoration. Matched on the schema part of
    # a qualified name, case-insensitively.
    if blocked_schemas:
        lowered = {s.lower() for s in blocked_schemas}
        for tbl in stmt.find_all(exp.Table):
            parts = [p.name for p in tbl.parts]
            if len(parts) >= 2 and parts[-2].lower() in lowered:
                out.append(
                    f"Schema `{parts[-2]}` is not queryable on this engine. "
                    f"It holds server internals, not your data."
                )
                break

    # 1. Dangerous function names (anywhere in the tree). The set is the
    # Postgres baseline unioned with the target engine's own blocklist
    # (e.g. ClickHouse url/s3/remote; SQL Server OPENROWSET/OPENQUERY).
    for func_name in _function_names(stmt):
        if func_name in blocked_funcs and func_name in SQL_TEXT_FUNCS:
            out.append(
                f"Function `{func_name}` is blocked. It runs a text as SQL, and "
                f"QueryHub cannot check that text. Write the query directly. To "
                f"read many tables, use one SELECT for each table, joined with "
                f"UNION ALL.")
        elif func_name in blocked_funcs:
            out.append(
                f"Function `{func_name}` is blocked by the QueryHub safety "
                f"policy. It gives access to the file system, a remote server, "
                f"cluster control, another database or code execution. If you "
                f"need it, ask the DBA team to run the query outside QueryHub."
            )

    # 1b. A call into an extension schema that reaches outside the query.
    for schema, func_name in sorted(_schema_qualified_calls(stmt)):
        if schema in blocked_func_schemas:
            out.append(
                f"Function `{schema}.{func_name}` is blocked by the QueryHub "
                f"safety policy. It reaches outside the database or runs SQL "
                f"later. If you need it, ask the DBA team.")

    # 2. `COPY ... TO PROGRAM` / `COPY ... FROM PROGRAM`.
    # sqlglot models COPY as exp.Copy; the `program` flag is set when
    # the parser sees TO/FROM PROGRAM. Older sqlglot versions don't
    # set the attribute consistently, so fall back to the SQL string.
    if isinstance(stmt, exp.Copy):
        sql_text = stmt.sql(dialect=dialect).upper()
        if "PROGRAM" in sql_text:
            out.append(
                "COPY ... PROGRAM is blocked. It runs a shell command on the "
                "database server. Use COPY ... FROM or TO 'filename', or send "
                "the data through the client."
            )

    # 3. Cross-database / cross-server table references (engine opt-in).
    # A SQL Server login is scoped to one database on one instance, but a
    # 3-part name (database.schema.object) reaches another database and a
    # 4-part name (server.database.schema.object) reaches a linked server —
    # both slip past the approved target. sqlglot exposes the identifier
    # chain as `Table.parts`; 1-2 parts (object / schema.object) stay in
    # the connected database, so only >= 3 is a boundary crossing.
    if block_catalog_refs:
        seen: set[str] = set()
        for tbl in stmt.find_all(exp.Table):
            nparts = len(tbl.parts)
            if nparts < 3:
                continue
            ref = tbl.sql(dialect=dialect)
            if ref in seen:
                continue
            seen.add(ref)
            if nparts >= 4:
                out.append(
                    f"Cross-server reference `{ref}` is blocked. A 4-part "
                    f"name (server.database.schema.object) reaches a linked "
                    f"server outside the approved target. Use only objects in "
                    f"the target database, written as schema.object."
                )
            elif dialect == "athena":
                # Same rule, different thing named. Athena's first part is a
                # CATALOG, and the Athena console writes queries in exactly
                # this form (`awsdatacatalog.db.table`), so a reader who
                # copies one in deserves to be told what to drop rather than
                # to read about a "server" that does not exist here.
                out.append(
                    f"Catalog reference `{ref}` is blocked. A 3-part name "
                    f"(catalog.database.table) can reach a federated catalog "
                    f"outside the approved target. Remove the catalog prefix "
                    f"and use database.table."
                )
            elif not allow_other_database:
                out.append(
                    f"Cross-database reference `{ref}` is blocked. A 3-part "
                    f"name (database.schema.object) reaches another database "
                    f"on the server. Query only the approved target database. "
                    f"Remove the database prefix and use schema.object."
                )

    # 4. `pg_sleep(N)` with large N.
    for func_call in stmt.find_all(exp.Anonymous):
        name = anon_name(func_call)
        if name in {"pg_sleep", "pg_sleep_for", "pg_sleep_until"}:
            arg = (func_call.expressions or [None])[0]
            seconds = _literal_number(arg)
            if seconds is None or seconds > _PG_SLEEP_MAX_SECONDS:
                out.append(
                    f"`{name}` is blocked with this argument. The limit is "
                    f"{_PG_SLEEP_MAX_SECONDS}s. A long sleep holds a connection "
                    f"slot for its full duration, so it can cause a denial of "
                    f"service, even on an RO connection."
                )

    return out


def anon_name(func: exp.Expression) -> str:
    """Lowercased name of an Anonymous function call, quoted or not.

    sqlglot puts a bare name in `.this` as a plain string, but a QUOTED call —
    `"pg_read_file"(...)`, which PostgreSQL resolves to the same function —
    gives `.this` an `exp.Identifier`. Code that assumed a string either
    skipped the call entirely (so quoting a name walked straight past the
    dangerous-function blocklist) or crashed on `.lower()`. Returns "" when no
    name can be resolved."""
    raw = getattr(func, "this", None)
    if isinstance(raw, str):
        return raw.lower()
    name = getattr(raw, "name", None) or getattr(raw, "this", None)
    return name.lower() if isinstance(name, str) else ""


def _schema_qualified_calls(node: exp.Expression) -> set[tuple[str, str]]:
    """(schema, function) for each call written with a schema, lowercased.

    sqlglot gives `cron.schedule(...)` as a Dot of a name and a call, and the
    same call in FROM as a Table whose `this` is the call."""
    found: set[tuple[str, str]] = set()
    for dot in node.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):
            left = dot.this.expression if isinstance(dot.this, exp.Dot) else dot.this
            schema = getattr(left, "name", "") or ""
            found.add((schema.lower(), _call_name(dot.expression)))
    for table in node.find_all(exp.Table):
        if isinstance(table.this, exp.Func) and table.db:
            found.add((table.db.lower(), _call_name(table.this)))
    return found


def _call_name(func) -> str:
    if isinstance(func, exp.Anonymous):
        return anon_name(func)
    if not isinstance(func, exp.Func):
        return ""
    try:
        return (func.sql_name() or "").lower()
    except Exception:
        return ""


def _function_names(node: exp.Expression) -> set[str]:
    """Every function-call name in the tree, lowercased. Covers both
    built-in functions (sqlglot has subclasses for them like
    exp.Substring, exp.JSONExtract — we resolve their sql_name) and
    user-callable / anonymous ones (exp.Anonymous, whose `.this`
    carries the raw name, quoted or bare)."""
    names: set[str] = set()
    for func in node.find_all(exp.Func):
        # Anonymous: pg_read_file, lo_export, dblink_connect — these
        # are the ones we usually care about.
        if isinstance(func, exp.Anonymous):
            name = anon_name(func)
            if name:
                names.add(name)
            continue
        # Built-in mapped subclasses (exp.Substring etc.) won't ever
        # match _DANGEROUS_FUNCS today, but if sqlglot grows a
        # dedicated subclass for one of these functions later, we'd
        # still catch it via sql_name.
        try:
            sql_name = func.sql_name()
            if sql_name:
                names.add(sql_name.lower())
        except Exception:
            pass
    return names


def _literal_number(node) -> float | None:
    """Return a numeric value if `node` is a literal number, else
    None (means "we can't tell, treat conservatively")."""
    if node is None:
        return None
    try:
        if isinstance(node, exp.Literal):
            if node.is_number:
                return float(node.this)
        if isinstance(node, exp.Neg):
            inner = _literal_number(node.this)
            return -inner if inner is not None else None
        if isinstance(node, exp.Cast):
            return _literal_number(node.this)
    except Exception:
        pass
    return None
