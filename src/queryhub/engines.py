"""Per-engine strategy: how the bot treats each database engine.

A target's `engine` column (migrations/068) selects a spec here. Code
that parses SQL, reasons about safety, or opens a connection consults the
spec instead of assuming Postgres everywhere.

Three engines carry a spec today:

  - **postgres** — the full three-tier model (RO/RW/DDL) the bot was
    built around. All the classification fields below are None, so
    query_safety falls back to its own module constants: Postgres
    behavior is byte-identical to before this module existed.

  - **mssql** (SQL Server) — also three-tier. T-SQL parses under the
    sqlglot `tsql` dialect; the leading-word allow-list, RW/DDL keyword
    sets and banned-word reasons are T-SQL-specific (DENY exists, EXEC /
    BULK INSERT / BACKUP / DBCC / USE are banned), and a set of rowset
    functions that turn a plain SELECT into a cross-server / file read
    (OPENROWSET / OPENQUERY / OPENDATASOURCE) is blocked outright, as are
    multi-part table names that leave the connected database — 3-part
    `database.schema.object` (another DB on the instance) and 4-part
    `server.database.schema.object` (a linked server). The PG `SET LOCAL`
    tuning prelude and pre-flight EXPLAIN don't apply.

  - **clickhouse** — read-only for everyone but a super-admin. Only
    SELECT/WITH are accepted (no RW/DDL tier). Table functions are
    default-deny (only benign generators pass), the dictionary and
    remote/file functions are blocked, and so is an inline SETTINGS clause.
    Executes over the native protocol (9440, TLS) with no settings sent,
    because the RO login is readonly=1 and refuses every one
    (clickhouse_exec.py). A super-admin may also run the statements in
    `_CLICKHOUSE_SUPER_LEADING` (`super_admin_writes`). They run at the DDL
    tier: the DDL login connects and enters the role in `super_ddl_role`
    with SET ROLE, as the PostgreSQL path does.

  - **athena** — read-only, and the first engine with no host to connect
    to: a query is an API call against a workgroup, and the identity is a
    role the gateway assumes rather than a password it stores. Only
    SELECT/WITH are accepted, which is what refuses the statements that
    would WRITE through a read-only warehouse — `CREATE TABLE AS`,
    `INSERT INTO`, `UNLOAD`, `MSCK REPAIR`, and `USING EXTERNAL FUNCTION`,
    whose Lambda call is a statement PREFIX rather than something buried
    in a SELECT (measured against the parser, 2026-09-19). A federated
    catalog is reached by naming it, so the cross-catalog rule written for
    SQL Server does that job here unchanged. Executes through
    athena_exec.py. Its targets follow the archive rule unless the target
    turns auto-approve on or off (`archive_rule_applies`): only a read
    skips review, and only for an admin, the owning team's lead or a
    waiver holder (`auto_approve.decision`); the fingerprint cache never
    applies, and nobody but a super-admin is shown holding more than RO
    (`shown_tier`).

`WIRED_ENGINES` gates execution: an engine can carry a spec (so its
safety profile is enforced the moment a target is tagged with it) before
its driver + execution dispatch exist. A known-but-unwired engine FAILS
CLOSED — it is never routed through the Postgres path, which would skip
its own dialect and dangerous-function blocklist.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import overload


@dataclass(frozen=True)
class EngineSpec:
    name: str
    # Dialect passed to sqlglot.parse(read=...) / .sql(dialect=...).
    sqlglot_dialect: str
    # Read-only engine: only SELECT / WITH are accepted; there is no
    # RW/DDL credential tier and no data-modifying statement is allowed.
    read_only: bool = False
    # Function names that must never appear in a query, even inside a
    # SELECT. Matched case-insensitively against function / table-function
    # call names in the parsed AST (enforced in the safety layer).
    blocked_functions: frozenset = field(default_factory=frozenset)
    # DEFAULT-DENY allow-list of table functions permitted in a FROM
    # clause (read_only engines only). Anything not listed is rejected.
    table_function_allowlist: frozenset = field(default_factory=frozenset)
    # Schemas a read_only engine must never read from.
    blocked_schemas: frozenset = field(default_factory=frozenset)
    # The namespace an unqualified object name lands in when nothing else
    # says otherwise ('public' on Postgres, 'dbo' on SQL Server). This is a
    # DISPLAY/last-resort default only: the schema catalog records the real
    # schema of every relation, and the UI qualifies from that. It exists so
    # nothing has to hardcode 'public' — which was wrong for most of this
    # fleet, where the majority of tables live outside it.
    default_schema: str = "public"
    # Namespaces that hold the engine's own catalog rather than user data.
    # The snapshot skips them; autocomplete offers them separately.
    system_schemas: frozenset = frozenset({"pg_catalog", "information_schema"})
    # Name prefixes that identify a catalog relation even UNQUALIFIED, because
    # the engine puts its catalog on the implicit search path. `pg_roles` is a
    # catalog view whether or not anyone writes `pg_catalog.` in front of it.
    # Needed as a separate field from `system_schemas` because the qualified
    # form is not always available: this is matched against a bare table name.
    # Empty for engines whose system objects are always schema-qualified (a
    # bare `tables` is a user table, NOT information_schema.tables — that view
    # is not on any default search path, so prefix-matching it would exempt
    # ordinary user data).
    system_table_prefixes: frozenset = frozenset({"pg_"})
    # Block table references that name a catalog/database (3-part:
    # database.schema.object) or a server (4-part: server.database.
    # schema.object). For an engine whose login is scoped to one database
    # on one instance (SQL Server), such a reference escapes the approved
    # target — reaching another database, or a linked server. Postgres
    # can't address another database in one connection at all (cross-DB
    # goes through dblink / FDW, which are blocked as functions), and
    # ClickHouse treats `database.table` as normal same-instance
    # addressing — so this stays False for them.
    block_catalog_refs: bool = False

    # --- statement classification -------------------------------------
    # These override query_safety's module-level constants per engine.
    # None = "use the Postgres defaults in query_safety" — so the postgres
    # spec leaves every field None and its behavior is byte-identical to
    # the pre-engine code. A non-Postgres three-tier engine (MSSQL) fills
    # these with its own dialect's keyword sets.
    allowed_leading: frozenset | None = None      # allowed leading words
    banned_leading: dict | None = None            # leading word -> reason
    rw_keywords: frozenset | None = None          # classify as 'rw'
    ddl_keywords: frozenset | None = None          # classify as 'ddl'
    destructive_keywords: frozenset | None = None  # destructive-flag set
    # Leading words that a super-admin may run although `banned_leading` or
    # the allow-list refuses them for everyone else. Each one runs a body that
    # no guard can inspect, so query_safety classifies it at the top tier
    # (with one listed exception for SQL Server system procedures). Growing
    # this set is a security decision.
    super_admin_leading: frozenset[str] = frozenset()
    # A `read_only` engine where a super-admin may still write: the read-only
    # gate lets the words in `super_admin_leading` through for a super-admin,
    # and the read-only SETTINGS refusal does not apply to them. Everybody
    # else still gets only reads.
    super_admin_writes: bool = False
    # PG `SET LOCAL <param>` tuning prelude. False => a leading SET is
    # rejected (T-SQL SET is a different construct, not needed for /sql).
    set_local_supported: bool = True
    # Pre-flight EXPLAIN (FORMAT JSON) is Postgres syntax. False => the
    # pre-flight EXPLAIN no-ops (the safety layer is the real guard).
    supports_explain: bool = True

    # Catalog query listing the database's callable routines, run with the RO
    # credential by the schema snapshot. Columns it must return:
    #   schema_name, routine_name, routine_kind, arg_signature, returns
    #
    # None means "this engine has no routine scan", which is the honest state for
    # a spec-only engine: the catalog simply holds no functions for it and
    # autocomplete offers none, rather than a Postgres query being run against a
    # dialect that would reject it. That is the engine dimension the suggestion
    # pool was missing — it was Postgres-shaped for every target.
    routines_sql: str | None = None

    # Catalog queries for the navigator tree (migration 232). The schema
    # snapshot runs each one with the RO credential. None means "this engine
    # has no such scan": the catalog holds no rows of that kind and the tree
    # draws no folder. Each query returns at most the cap + 1 rows, so the
    # snapshot can tell that it cut the list. Columns each one must return:
    #   partitions_sql: parent_schema, parent_name, schema_name, partition_name,
    #       partition_number, bound, row_estimate, total_bytes, is_partitioned
    #   sequences_sql: schema_name, object_name, data_type, start_value,
    #       increment_by, min_value, max_value, cycle (no current value)
    #   triggers_sql: schema_name, object_name, parent_name, timing, events,
    #       enabled, level, function_name
    #   types_sql: schema_name, object_name, type_kind, summary
    partitions_sql: str | None = None
    sequences_sql: str | None = None
    triggers_sql: str | None = None
    types_sql: str | None = None

    # --- execution ----------------------------------------------------
    # Driver family the executor dispatches on. 'psycopg' is the original
    # (Postgres) path; 'pyodbc' is SQL Server via the Microsoft ODBC
    # driver. Read-only spec-only engines can leave the default.
    driver: str = "psycopg"
    default_port: int = 5432
    # Whether a connection needs a username/password at all. False for an
    # engine whose identity is an assumed role (Athena): there is no secret to
    # store, so `targets.get_credentials` has nothing to return and callers
    # must not treat its absence as "this target is not provisioned yet".
    # Read by the schema refresh and by the execution dispatch -- not a label.
    requires_credentials: bool = True

    # --- approval -----------------------------------------------------
    # Whether everything that skips review elsewhere (every waiver, and the
    # fingerprint approval cache) may skip it on this engine's targets when
    # the target itself says nothing. A target overrides it with
    # `engine_config.auto_approve`; read it through `auto_approve_allowed`,
    # never from here directly. False puts the target under the archive rule
    # (`archive_rule_applies`, `auto_approve.decision`) rather than shutting
    # every door. A super-admin's own submission is a separate rule and does
    # not ask.
    auto_approve_default: bool = True

    # --- what a screen says ---------------------------------------------
    # The highest tier anybody but a super-admin is SHOWN holding on this
    # engine's targets, or None for no ceiling. Display only: `read_only` is
    # what refuses a write, for everyone, and no grant row changes. Read it
    # through `shown_tier`.
    tier_ceiling: str | None = None


# Routines a Postgres RO login may call. pg_proc rather than
# information_schema.routines: the latter hides anything the role cannot execute,
# which silently shortens the list for exactly the RO credential doing the scan,
# and it does not distinguish an aggregate from a plain function. prokind covers
# f(unction) / a(ggregate) / w(indow); p(rocedure) is included so CALL targets
# appear. System schemas are excluded here — the built-ins are already offered by
# the editor's static keyword pool, and pg_catalog alone would add ~3000 rows.
_PG_ROUTINES_SQL = """
SELECT n.nspname                                   AS schema_name,
       p.proname                                   AS routine_name,
       CASE p.prokind WHEN 'a' THEN 'aggregate'
                      WHEN 'w' THEN 'window'
                      WHEN 'p' THEN 'procedure'
                      ELSE 'function' END          AS routine_kind,
       pg_get_function_arguments(p.oid)            AS arg_signature,
       pg_get_function_result(p.oid)               AS returns
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
  AND n.nspname NOT LIKE 'pg_temp%'
ORDER BY 1, 2
"""

# The most rows of one kind that the snapshot keeps per database. The queries
# below fetch one row more, so the snapshot can log that it cut the list.
CATALOG_OBJECTS_CAP = 5000
CATALOG_PARTITIONS_CAP = 20000

_PG_NOT_SYSTEM = (
    "{n}.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND {n}.nspname NOT LIKE 'pg\\_toast%' "
    "AND {n}.nspname NOT LIKE 'pg\\_temp%'")

# Declarative partitions: one row per direct child, so a nested partition keeps
# its own parent. Rows and bytes of a child that is partitioned itself are the
# sums over its own tree, as for a parent in schema_tables.
_PG_PARTITIONS_SQL = f"""
SELECT pn.nspname AS parent_schema,
       p.relname AS parent_name,
       n.nspname AS schema_name,
       c.relname AS partition_name,
       NULL::int AS partition_number,
       pg_get_expr(c.relpartbound, c.oid) AS bound,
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
       c.relkind = 'p' AS is_partitioned
  FROM pg_inherits i
  JOIN pg_class c ON c.oid = i.inhrelid AND c.relispartition
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_class p ON p.oid = i.inhparent
  JOIN pg_namespace pn ON pn.oid = p.relnamespace
 WHERE {_PG_NOT_SYSTEM.format(n='pn')}
 ORDER BY pn.nspname, p.relname, n.nspname, c.relname
 LIMIT {CATALOG_PARTITIONS_CAP + 1}
"""

# The definition only. The current value is left out on purpose: it changes
# all the time, so each hourly snapshot would rewrite every sequence row.
_PG_SEQUENCES_SQL = f"""
SELECT s.schemaname AS schema_name,
       s.sequencename AS object_name,
       format_type(s.data_type, NULL) AS data_type,
       s.start_value::text AS start_value,
       s.increment_by::text AS increment_by,
       s.min_value::text AS min_value,
       s.max_value::text AS max_value,
       s.cycle AS cycle
  FROM pg_sequences s
 WHERE {_PG_NOT_SYSTEM.format(n='s').replace('s.nspname', 's.schemaname')}
 ORDER BY 1, 2
 LIMIT {CATALOG_OBJECTS_CAP + 1}
"""

# User triggers on tables, views and foreign tables. tgisinternal drops the
# triggers that constraints make. A trigger on a partition child is left out,
# like the child itself (it is mostly a clone of the parent's trigger).
# tgtype bits: 1 row, 2 before, 4 insert, 8 delete, 16 update, 32 truncate,
# 64 instead of.
_PG_TRIGGERS_SQL = f"""
SELECT n.nspname AS schema_name,
       t.tgname AS object_name,
       c.relname AS parent_name,
       CASE WHEN t.tgtype & 2 <> 0 THEN 'BEFORE'
            WHEN t.tgtype & 64 <> 0 THEN 'INSTEAD OF'
            ELSE 'AFTER' END AS timing,
       concat_ws(' OR ',
                 CASE WHEN t.tgtype & 4 <> 0 THEN 'INSERT' END,
                 CASE WHEN t.tgtype & 16 <> 0 THEN 'UPDATE' END,
                 CASE WHEN t.tgtype & 8 <> 0 THEN 'DELETE' END,
                 CASE WHEN t.tgtype & 32 <> 0 THEN 'TRUNCATE' END) AS events,
       t.tgenabled <> 'D' AS enabled,
       CASE WHEN t.tgtype & 1 <> 0 THEN 'row' ELSE 'statement' END AS level,
       t.tgfoid::regproc::text AS function_name
  FROM pg_trigger t
  JOIN pg_class c ON c.oid = t.tgrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE NOT t.tgisinternal
   AND NOT c.relispartition
   AND {_PG_NOT_SYSTEM.format(n='n')}
 ORDER BY 1, 3, 2
 LIMIT {CATALOG_OBJECTS_CAP + 1}
"""

# User-defined types: enum, domain, composite (a free-standing one, not the row
# type of a table) and range. Types that an extension owns are left out.
_PG_TYPES_SQL = f"""
SELECT n.nspname AS schema_name,
       t.typname AS object_name,
       CASE t.typtype WHEN 'e' THEN 'enum' WHEN 'd' THEN 'domain'
                      WHEN 'c' THEN 'composite' ELSE 'range' END AS type_kind,
       CASE t.typtype
         WHEN 'e' THEN (SELECT string_agg(quote_literal(e.enumlabel), ', '
                                          ORDER BY e.enumsortorder)
                          FROM pg_enum e WHERE e.enumtypid = t.oid)
         WHEN 'd' THEN format_type(t.typbasetype, t.typtypmod)
                       || CASE WHEN t.typnotnull THEN ' NOT NULL' ELSE '' END
         WHEN 'c' THEN (SELECT string_agg(quote_ident(a.attname) || ' '
                                          || format_type(a.atttypid, a.atttypmod),
                                          ', ' ORDER BY a.attnum)
                          FROM pg_attribute a
                         WHERE a.attrelid = t.typrelid AND a.attnum > 0
                           AND NOT a.attisdropped)
         ELSE (SELECT format_type(r.rngsubtype, NULL)
                 FROM pg_range r WHERE r.rngtypid = t.oid)
       END AS summary
  FROM pg_type t
  JOIN pg_namespace n ON n.oid = t.typnamespace
 WHERE t.typtype IN ('e', 'd', 'c', 'r')
   AND (t.typtype <> 'c'
        OR (SELECT rc.relkind FROM pg_class rc WHERE rc.oid = t.typrelid) = 'c')
   AND NOT EXISTS (SELECT 1 FROM pg_depend d
                    WHERE d.classid = 'pg_type'::regclass AND d.objid = t.oid
                      AND d.deptype = 'e')
   AND {_PG_NOT_SYSTEM.format(n='n')}
 ORDER BY 1, 2
 LIMIT {CATALOG_OBJECTS_CAP + 1}
"""


POSTGRES = EngineSpec(
    name="postgres",
    sqlglot_dialect="postgres",
    read_only=False,
    blocked_functions=frozenset(),  # PG dangerous-fn list stays in ast_safety
    # LOCK, CHECKPOINT and SECURITY LABEL joined DO and CALL on 2026-12-19
    # (operator: a super-admin does what a desktop client does). Savepoints,
    # cursors, prepared statements and async messages joined on 2026-12-20.
    # query_safety.SUPER_ADMIN_LEADING explains why each one is safe here.
    super_admin_leading=frozenset({
        "DO", "CALL", "LOCK", "CHECKPOINT", "SECURITY",
        "SAVEPOINT", "RELEASE", "DECLARE", "FETCH", "MOVE", "CLOSE",
        "PREPARE", "EXECUTE", "DEALLOCATE", "NOTIFY", "LISTEN", "UNLISTEN"}),
    routines_sql=_PG_ROUTINES_SQL,
    partitions_sql=_PG_PARTITIONS_SQL,
    sequences_sql=_PG_SEQUENCES_SQL,
    triggers_sql=_PG_TRIGGERS_SQL,
    types_sql=_PG_TYPES_SQL,
    driver="psycopg",
    default_port=5432,
)


# ---------------------------------------------------------------------------
# SQL Server (MSSQL) — three-tier, T-SQL dialect.
# ---------------------------------------------------------------------------

# Leading words accepted for a T-SQL statement. No EXPLAIN/SHOW/VALUES-only
# read forms beyond these; no PG maintenance verbs (VACUUM/REINDEX/...).
_MSSQL_ALLOWED_LEADING = frozenset({
    # Read
    "SELECT", "WITH", "VALUES",
    # DML
    "INSERT", "UPDATE", "DELETE", "MERGE",
    # DDL — schema
    "CREATE", "ALTER", "DROP", "TRUNCATE",
    # DDL — permissions (T-SQL adds DENY)
    "GRANT", "REVOKE", "DENY",
})

# Leading words explicitly rejected with a specific reason. EXEC/EXECUTE
# is the big one: it runs stored procedures and dynamic SQL (xp_cmdshell,
# sp_configure, sp_executesql) that the tier model can't classify — so it
# is banned for everyone but a super-admin (`super_admin_leading`). A
# super-admin's EXEC still passes query_safety._mssql_exec_blockers, which
# refuses dynamic SQL and the procedures in `_MSSQL_BLOCKED`.
_MSSQL_BANNED_LEADING = {
    "EXEC":        "EXEC / stored-procedure execution is not allowed (it can run dynamic SQL or xp_cmdshell). Submit the actual statement instead.",
    "EXECUTE":     "EXECUTE / stored-procedure execution is not allowed.",
    "USE":         "USE (switching database) is not allowed — choose the target database when you submit.",
    "GO":          "GO batch separators are not allowed — submit a single batch.",
    "BULK":        "BULK INSERT is not allowed (it reads a server-side file).",
    "BACKUP":      "BACKUP is not allowed.",
    "RESTORE":     "RESTORE is not allowed.",
    "DBCC":        "DBCC commands are not allowed.",
    "KILL":        "KILL is not allowed.",
    "SHUTDOWN":    "SHUTDOWN is not allowed.",
    "RECONFIGURE": "RECONFIGURE is not allowed.",
    "WAITFOR":     "WAITFOR (delay) is not allowed.",
    "DECLARE":     "Variable / cursor blocks (DECLARE) are not allowed.",
    "OPEN":        "Cursors (OPEN) are not allowed.",
    "FETCH":       "Cursors (FETCH) are not allowed.",
    "CLOSE":       "Cursors (CLOSE) are not allowed.",
    "DEALLOCATE":  "Cursors (DEALLOCATE) are not allowed.",
    "BEGIN":       "Don't include BEGIN — the bot manages the transaction.",
    "COMMIT":      "Don't include COMMIT — the bot manages the transaction.",
    "ROLLBACK":    "Don't include ROLLBACK — the bot manages the transaction.",
    "SAVE":        "SAVE TRANSACTION is not allowed.",
    "PRINT":       "PRINT is not allowed.",
    "THROW":       "THROW is not allowed.",
}

# The words of `_MSSQL_BANNED_LEADING` that a super-admin may run.
_MSSQL_SUPER_LEADING = frozenset({
    "EXEC", "EXECUTE", "DBCC", "DECLARE", "OPEN", "FETCH", "CLOSE",
    "DEALLOCATE", "PRINT", "THROW", "WAITFOR", "BULK",
    "SAVE", "USE", "RECONFIGURE", "RAISERROR"})

_MSSQL_RW_KEYWORDS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
_MSSQL_DDL_KEYWORDS = frozenset({
    "CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "DENY",
})
_MSSQL_DESTRUCTIVE = frozenset({
    "UPDATE", "DELETE", "DROP", "TRUNCATE", "ALTER",
    "GRANT", "REVOKE", "DENY", "INSERT", "CREATE", "MERGE",
})

# Rowset / file / cross-server functions callable INSIDE a SELECT (so they
# would classify as read-only) that read remote hosts, other servers, or
# the server filesystem. Blocked regardless of tier. Names lower-cased.
_MSSQL_BLOCKED = frozenset({
    # rowset / cross-server / ad-hoc distributed queries
    "openrowset", "openquery", "opendatasource", "openxml",
    # file-reading table-valued functions
    "fn_get_audit_file", "fn_trace_gettable", "fn_xe_file_target_read_file",
    # extended / OLE-automation / mail procs. A super-admin's EXEC of one of
    # these is refused by name (query_safety._mssql_exec_blockers). They also
    # stay here in case a future parser surfaces them as function calls.
    "xp_cmdshell", "xp_dirtree", "xp_fileexist", "xp_subdirs",
    "xp_regread", "xp_regwrite", "xp_regdeletevalue",
    "sp_configure", "sp_executesql", "sp_oacreate", "sp_oamethod",
    "sp_send_dbmail", "xp_delete_file",
})

# T-SQL routines. sys.objects, not INFORMATION_SCHEMA.ROUTINES: the latter omits
# table-valued functions and reports nothing useful for aggregates. `type` covers
# FN (scalar), IF/TF (inline / multi-statement table-valued), AF (CLR aggregate)
# and P (procedure). Microsoft-shipped objects are excluded — is_ms_shipped filters
# the thousands of sys.* built-ins, which the editor's static pool already covers.
_MSSQL_ROUTINES_SQL = """
SELECT SCHEMA_NAME(o.schema_id)                    AS schema_name,
       o.name                                      AS routine_name,
       CASE o.type WHEN 'P'  THEN 'procedure'
                   WHEN 'AF' THEN 'aggregate'
                   WHEN 'IF' THEN 'function'
                   WHEN 'TF' THEN 'function'
                   ELSE 'function' END             AS routine_kind,
       STUFF((SELECT ', ' + p.name + ' ' + TYPE_NAME(p.user_type_id)
              FROM sys.parameters p
              WHERE p.object_id = o.object_id AND p.parameter_id > 0
              ORDER BY p.parameter_id
              FOR XML PATH('')), 1, 2, '')         AS arg_signature,
       TYPE_NAME((SELECT TOP 1 r.user_type_id FROM sys.parameters r
                  WHERE r.object_id = o.object_id AND r.parameter_id = 0))
                                                   AS returns
FROM sys.objects o
WHERE o.type IN ('FN', 'IF', 'TF', 'AF', 'P')
  AND o.is_ms_shipped = 0
ORDER BY 1, 2
"""

# Partitions of tables on a partition scheme, one row per partition of the heap
# or the clustered index. A table that is not partitioned has no scheme, so the
# join leaves it out. The bound is the boundary value next to the partition:
# "<= v" for RANGE LEFT, ">= v" for RANGE RIGHT, NULL for the open end.
_MSSQL_PARTITIONS_SQL = f"""
SELECT TOP {CATALOG_PARTITIONS_CAP + 1}
       s.name AS parent_schema,
       o.name AS parent_name,
       s.name AS schema_name,
       CONVERT(varchar(11), p.partition_number) AS partition_name,
       p.partition_number AS partition_number,
       CASE WHEN prv.value IS NULL THEN NULL
            WHEN pf.boundary_value_on_right = 1 THEN '>= '
            ELSE '<= ' END + CONVERT(nvarchar(4000), prv.value, 121) AS bound,
       p.rows AS row_estimate,
       (SELECT SUM(a.used_pages) * 8 * 1024
          FROM sys.partitions p2
          JOIN sys.allocation_units a ON a.container_id = p2.partition_id
         WHERE p2.object_id = p.object_id
           AND p2.partition_number = p.partition_number) AS total_bytes,
       CAST(0 AS bit) AS is_partitioned
  FROM sys.partitions p
  JOIN sys.objects o ON o.object_id = p.object_id
  JOIN sys.schemas s ON s.schema_id = o.schema_id
  JOIN sys.indexes i ON i.object_id = p.object_id AND i.index_id = p.index_id
  JOIN sys.partition_schemes ps ON ps.data_space_id = i.data_space_id
  JOIN sys.partition_functions pf ON pf.function_id = ps.function_id
  LEFT JOIN sys.partition_range_values prv
         ON prv.function_id = pf.function_id
        AND prv.boundary_id = p.partition_number
                              - CASE WHEN pf.boundary_value_on_right = 1 THEN 1 ELSE 0 END
 WHERE p.index_id IN (0, 1) AND o.type = 'U' AND o.is_ms_shipped = 0
 ORDER BY s.name, o.name, p.partition_number
"""

# The definition only. current_value is left out, as on PostgreSQL.
_MSSQL_SEQUENCES_SQL = f"""
SELECT TOP {CATALOG_OBJECTS_CAP + 1}
       SCHEMA_NAME(sq.schema_id) AS schema_name,
       sq.name AS object_name,
       TYPE_NAME(sq.user_type_id) AS data_type,
       CONVERT(nvarchar(40), sq.start_value) AS start_value,
       CONVERT(nvarchar(40), sq.increment) AS increment_by,
       CONVERT(nvarchar(40), sq.minimum_value) AS min_value,
       CONVERT(nvarchar(40), sq.maximum_value) AS max_value,
       sq.is_cycling AS cycle
  FROM sys.sequences sq
 WHERE sq.is_ms_shipped = 0
 ORDER BY 1, 2
"""

# DML triggers (on a table or a view) and database-level DDL triggers. A
# database-level trigger has no schema and no table, so both are ''.
_MSSQL_TRIGGERS_SQL = f"""
SELECT TOP {CATALOG_OBJECTS_CAP + 1}
       CASE WHEN tr.parent_class = 0 THEN ''
            ELSE OBJECT_SCHEMA_NAME(tr.parent_id) END AS schema_name,
       tr.name AS object_name,
       CASE WHEN tr.parent_class = 0 THEN ''
            ELSE OBJECT_NAME(tr.parent_id) END AS parent_name,
       CASE WHEN tr.is_instead_of_trigger = 1 THEN 'INSTEAD OF'
            ELSE 'AFTER' END AS timing,
       STUFF((SELECT ' OR ' + te.type_desc
                FROM sys.trigger_events te
               WHERE te.object_id = tr.object_id
               ORDER BY te.type
                 FOR XML PATH('')), 1, 4, '') AS events,
       CASE WHEN tr.is_disabled = 1 THEN 0 ELSE 1 END AS enabled,
       CASE WHEN tr.parent_class = 0 THEN 'database'
            ELSE 'statement' END AS level,
       CAST(NULL AS nvarchar(1)) AS function_name
  FROM sys.triggers tr
 WHERE tr.is_ms_shipped = 0
 ORDER BY 1, 3, 2
"""

# User-defined alias types (with the base type) and table types (with the
# column list).
_MSSQL_TYPES_SQL = f"""
SELECT TOP {CATALOG_OBJECTS_CAP + 1}
       SCHEMA_NAME(t.schema_id) AS schema_name,
       t.name AS object_name,
       CASE WHEN t.is_table_type = 1 THEN 'table'
            WHEN t.is_assembly_type = 1 THEN 'clr'
            ELSE 'alias' END AS type_kind,
       CASE WHEN t.is_table_type = 1 THEN
              STUFF((SELECT ', ' + c.name + ' ' + TYPE_NAME(c.user_type_id)
                       FROM sys.columns c
                      WHERE c.object_id = tt.type_table_object_id
                      ORDER BY c.column_id
                        FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 2, '')
            WHEN t.is_assembly_type = 1 THEN NULL
            ELSE TYPE_NAME(t.system_type_id)
                 + CASE
                     WHEN TYPE_NAME(t.system_type_id) IN ('varchar', 'char', 'varbinary', 'binary')
                       THEN '(' + CASE WHEN t.max_length = -1 THEN 'max'
                                       ELSE CONVERT(varchar(11), t.max_length) END + ')'
                     WHEN TYPE_NAME(t.system_type_id) IN ('nvarchar', 'nchar')
                       THEN '(' + CASE WHEN t.max_length = -1 THEN 'max'
                                       ELSE CONVERT(varchar(11), t.max_length / 2) END + ')'
                     WHEN TYPE_NAME(t.system_type_id) IN ('decimal', 'numeric')
                       THEN '(' + CONVERT(varchar(11), t.precision) + ', '
                                + CONVERT(varchar(11), t.scale) + ')'
                     ELSE '' END
                 + CASE WHEN t.is_nullable = 0 THEN ' NOT NULL' ELSE '' END
       END AS summary
  FROM sys.types t
  LEFT JOIN sys.table_types tt ON tt.user_type_id = t.user_type_id
 WHERE t.is_user_defined = 1
 ORDER BY 1, 2
"""


MSSQL = EngineSpec(
    name="mssql",
    sqlglot_dialect="tsql",
    read_only=False,
    default_schema="dbo",
    system_schemas=frozenset({"sys", "INFORMATION_SCHEMA"}),
    # T-SQL system objects are always reached as `sys.x` / `INFORMATION_SCHEMA.x`,
    # so there is no unqualified form to recognise — and a prefix rule here
    # would be a hole, not a convenience.
    system_table_prefixes=frozenset(),
    blocked_functions=_MSSQL_BLOCKED,
    allowed_leading=_MSSQL_ALLOWED_LEADING,
    banned_leading=_MSSQL_BANNED_LEADING,
    rw_keywords=_MSSQL_RW_KEYWORDS,
    ddl_keywords=_MSSQL_DDL_KEYWORDS,
    destructive_keywords=_MSSQL_DESTRUCTIVE,
    # A super-admin may run a stored procedure. query_safety still refuses
    # EXECUTE AS, dynamic SQL, linked servers, other databases and the
    # blocked procedures (`_mssql_exec_blockers`).
    # DBCC, variables and cursors, PRINT, THROW, WAITFOR and BULK INSERT
    # joined on 2026-12-20 (operator), then SAVE TRAN, USE, RECONFIGURE,
    # RAISERROR, SET options, GO and IF / WHILE / BEGIN ... END / TRY ...
    # CATCH blocks. ast_safety checks the shape of each one
    # (_MSSQL_OPAQUE_STATEMENTS). A batch with DECLARE or control flow goes to
    # the server whole (query_safety.MssqlBatch). BACKUP, RESTORE and
    # SHUTDOWN stay refused.
    super_admin_leading=_MSSQL_SUPER_LEADING,
    set_local_supported=False,   # T-SQL SET is a different construct
    supports_explain=False,      # no PG-style EXPLAIN (FORMAT JSON)
    block_catalog_refs=True,     # no cross-database / linked-server names
    routines_sql=_MSSQL_ROUTINES_SQL,
    partitions_sql=_MSSQL_PARTITIONS_SQL,
    sequences_sql=_MSSQL_SEQUENCES_SQL,
    triggers_sql=_MSSQL_TRIGGERS_SQL,
    types_sql=_MSSQL_TYPES_SQL,
    driver="pyodbc",
    default_port=1433,
)


# ---------------------------------------------------------------------------
# ClickHouse — read-only, native protocol (clickhouse_exec.py).
# ---------------------------------------------------------------------------

_CLICKHOUSE_BLOCKED = frozenset({
    "url", "urlcluster", "remote", "remotesecure", "cluster",
    "clusterallreplicas", "s3", "s3cluster", "gcs", "hdfs", "hdfscluster",
    "azureblobstorage", "azureblobstoragecluster",
    "file", "filecluster",
    "mysql", "postgresql", "jdbc", "odbc", "mongodb", "redis", "sqlite",
    "deltalake", "iceberg", "hudi",
    "executable",
    "joinget", "dictget", "dictgetordefault", "dictgetornull", "dicthas",
    "dictgethierarchy", "dictgetchildren", "dictgetdescendants", "dictisin",
    "dictgetall", "dictgetkeys",
    "addresstoline", "addresstolinewithinlines", "addresstosymbol", "demangle",
    "encrypt", "decrypt", "trydecrypt", "aes_encrypt_mysql", "aes_decrypt_mysql",
})
# DEFAULT-DENY: a table function not named here is refused, so a new one the
# server gains is refused too until someone decides it is harmless. These only
# generate rows; none reads anything outside the query.
_CLICKHOUSE_TABLE_FN_ALLOW = frozenset({
    "numbers", "numbers_mt", "generaterandom", "zeros", "zeros_mt", "values",
    "null", "generate_series", "generateseries",
})

# What a super-admin may run on ClickHouse besides SELECT/WITH. Each word runs
# at the DDL tier, in the elevated role (`super_ddl_role`). Left out on purpose:
# SET (it could change the session role), USE (each statement has its own
# connection), BACKUP and RESTORE (they write outside the server).
_CLICKHOUSE_SUPER_LEADING = frozenset({
    "INSERT", "ALTER", "DELETE", "UPDATE",
    "CREATE", "DROP", "TRUNCATE", "RENAME", "EXCHANGE", "ATTACH", "DETACH",
    "UNDROP", "OPTIMIZE", "GRANT", "REVOKE", "SYSTEM", "KILL", "CHECK",
    "SHOW", "DESCRIBE", "DESC", "EXISTS", "EXPLAIN",
})

CLICKHOUSE = EngineSpec(
    name="clickhouse",
    sqlglot_dialect="clickhouse",
    read_only=True,
    super_admin_leading=_CLICKHOUSE_SUPER_LEADING,
    super_admin_writes=True,
    blocked_functions=_CLICKHOUSE_BLOCKED,
    table_function_allowlist=_CLICKHOUSE_TABLE_FN_ALLOW,
    # No schema is off-limits. `system` and `information_schema` hold catalog
    # metadata a requester needs (table and partition sizes, columns, running
    # merges), and everyone who can reach them here already holds a ClickHouse
    # grant on this server; the login QueryHub uses reads all of them anyway
    # (operator decision, 2026-09-26). Opening them includes system.query_log
    # and system.processes, which show other sessions' SQL.
    blocked_schemas=frozenset(),
    supports_explain=False,
    set_local_supported=False,   # readonly=1 refuses every setting
    routines_sql=None,
    driver="clickhouse",
    # Native protocol over TLS. 8443 is the HTTPS port: the native client
    # there gets UNEXPECTED_PACKET_FROM_SERVER, and HTTP cannot cancel a
    # readonly query when the client goes away.
    default_port=9440,
    # The engine refuses every write, so a screen shows RO here, as it does on
    # an archive. A fleet-wide grant resolves to DDL on every target, and the
    # effective-access list said DDL on seven ClickHouse servers (2026-11-12).
    tier_ceiling="ro",
)


# ---------------------------------------------------------------------------
# Amazon Athena — read-only, executed through athena_exec.py.
# ---------------------------------------------------------------------------
#
# Athena is Trino, so `blocked_functions` is EMPTY on purpose rather than by
# omission. The functions that make a read-only engine dangerous elsewhere are
# the ones that reach outside the engine — ClickHouse's `url`/`s3`/`file`, SQL
# Server's `openrowset` — and Athena engine v3 has no equivalent: data comes
# from the catalog, and the one way to call out (a Lambda, via `USING EXTERNAL
# FUNCTION`) is a statement prefix, so the read-only leading-word gate refuses
# it before any of this is consulted. Padding the list with harmless Trino
# builtins would look like defence and teach the next reader nothing.
#
# `default_schema` is deliberately left at its default and MUST NOT be set to a
# Glue database name. A spec is per ENGINE; the Glue catalog and database are
# per TARGET (a second archive — a second service is already planned — arrives
# with its own database), so a default here would be a lie on the second one.
#
# `block_catalog_refs` is the SQL Server rule, doing the same job for a
# different reason: there, a 3-part name reaches another database on the
# instance; here, the first part names a CATALOG, which is how a federated
# connector (`"lambda:fn".db.tbl`) is addressed. One approved target means one
# catalog, so a reference that names its own is refused with the rest.
#
# `auto_approve_default` is False, which puts an Athena target under the
# archive rule unless the target says otherwise (operator decisions,
# 2026-09-20 and 2026-10-01). What a query costs here depends on the partitions
# it reads, so the same statement with a wider date range scans more data and
# costs more. The fingerprint cache ignores literal values by design, so it
# would let through the expensive variant of a query whose cheap variant was
# approved once; it never applies. A read skips review only for somebody
# trusted to weigh that: an admin, the lead of the team that owns the archive,
# or the holder of a waiver that covers it. Everyone else's goes to that lead
# and the admins (`auto_approve.decision`).
#
# `tier_ceiling` is RO for the same rule's first half: except super-admins,
# nobody holds more than RO on an archive. A fleet-wide grant resolves to DDL
# on every target, and the screens said so for the archive too.

ATHENA = EngineSpec(
    name="athena",
    sqlglot_dialect="athena",
    read_only=True,
    blocked_schemas=frozenset({"information_schema"}),
    system_schemas=frozenset({"information_schema"}),
    # Athena's system objects are always schema-qualified; a bare `tables` is
    # somebody's table, so a prefix rule here would exempt user data.
    system_table_prefixes=frozenset(),
    block_catalog_refs=True,
    set_local_supported=False,   # no session prelude on this engine
    supports_explain=False,      # Athena has EXPLAIN, but not PG's FORMAT JSON
    routines_sql=None,           # the catalog is Glue, and it holds no routines
    driver="athena",
    default_port=443,            # HTTPS to the regional Athena endpoint
    requires_credentials=False,  # the gateway assumes a role; nothing is stored
    auto_approve_default=False,  # the archive rule (see above)
    tier_ceiling="ro",           # nobody but a super-admin is shown more
)


_ENGINES = {e.name: e for e in (POSTGRES, MSSQL, CLICKHOUSE, ATHENA)}


def spec(engine: str | None) -> EngineSpec:
    """Resolve an engine name to its spec.

    None / empty / unknown falls back to Postgres — every legacy target
    is Postgres and the `target_servers.engine` CHECK constraint keeps
    real values to the known set, so this is a safe default rather than a
    silent mis-route.
    """
    return _ENGINES.get((engine or "postgres").strip().lower(), POSTGRES)


def auto_approve_override(target) -> bool | None:
    """The target's own answer, `engine_config.auto_approve`, or None.

    Only a JSON boolean is an answer. Anything else there (the string "false",
    a 0, null) is not, and means the engine's default: a string that reads as
    false must not act as true, and a typo must not switch on what the engine
    keeps off.
    """
    config = getattr(target, "engine_config", None)
    override = config.get("auto_approve") if isinstance(config, dict) else None
    return override if isinstance(override, bool) else None


def auto_approve_allowed(target) -> bool:
    """May EVERYTHING that skips review elsewhere skip it here: every waiver,
    and the fingerprint cache?

    The fingerprint cache asks this and nothing else, and so does anything that
    offers auto-approval with no request in hand (the read-burst nudge, a
    window request). Whether one request skips review is
    `auto_approve.decision`, which starts here: where this says no only because
    the engine keeps auto-approve off (`archive_rule_applies`), the archive rule
    still lets some reads through.

    `engine_config.auto_approve` on the target wins when it is a JSON boolean
    (`auto_approve_override`); otherwise the engine's default decides.

    No target means no exemption. A super-admin's own submission is a separate
    rule, decided by the caller, and does not ask this.
    """
    if target is None:
        return False
    override = auto_approve_override(target)
    if override is not None:
        return override
    return spec(getattr(target, "engine", None)).auto_approve_default


def archive_rule_applies(target) -> bool:
    """Is this target under the archive rule?

    It is where the ENGINE keeps auto-approve off (`auto_approve_default`, an
    Athena archive) and the target says nothing (`auto_approve_override`). The
    rule (operator, 2026-10-01) is `auto_approve.decision`'s: only a read skips
    review, and only for an admin, the owning team's lead or the holder of a
    waiver that covers it; the fingerprint cache never applies.

    A target that answers for itself is not under it. `true` behaves like any
    other target, waivers and the fingerprint cache included; `false` lets
    nothing skip review but a super-admin's own submission.
    """
    if target is None or auto_approve_override(target) is not None:
        return False
    return not spec(getattr(target, "engine", None)).auto_approve_default


_TIER_RANK = {"ro": 0, "rw": 1, "ddl": 2}


@overload
def shown_tier(engine: str | None, tier: str,
               super_admin: bool | Callable[[], bool] = ...) -> str: ...
@overload
def shown_tier(engine: str | None, tier: str | None,
               super_admin: bool | Callable[[], bool] = ...) -> str | None: ...
def shown_tier(engine: str | None, tier: str | None,
               super_admin: bool | Callable[[], bool] = False) -> str | None:
    """The tier a screen shows for `tier` on a target of this engine.

    Capped at the engine's `tier_ceiling`, except for a super-admin. An Athena
    archive caps at RO (operator rule, 2026-10-01: except super-admins,
    everyone is at most RO there): a fleet-wide grant resolves to DDL on every
    target, and every screen said DDL for the archive as well, where no write
    can run for anybody.

    Display only. The grant row is not changed and the decision is not made
    here: a write on a read-only engine is refused by `query_safety` for
    everyone, before any tier is compared.

    `super_admin` is a bool, or a callable answering it, which is asked only
    when the cap would change the answer -- so a screen listing a hundred
    targets reads the super-admin standing at most once, and only when an
    archive is among them. The case of `tier` is kept.
    """
    ceiling = spec(engine).tier_ceiling
    if not tier or ceiling is None:
        return tier
    if _TIER_RANK.get(tier.lower(), -1) <= _TIER_RANK[ceiling]:
        return tier
    if super_admin() if callable(super_admin) else super_admin:
        return tier
    return ceiling.upper() if tier.isupper() else ceiling


# Engines with a WIRED execution path (driver + dispatch + engine-aware
# safety). An engine can carry a spec (safety data) before it can execute.
# A target whose engine is known-but-not-yet-executable must FAIL CLOSED,
# never fall back to the Postgres path. This set grows as each engine's
# execution path is completed and validated against a real host.
# mssql: wired 2026-07-16 after the pyodbc dispatch + AG read-only routing
# (ApplicationIntent=ReadOnly → readable secondary) were validated live
# against a real SQL Server Availability Group (connect / route / execute /
# stream / PII mask).
# athena: wired 2026-09-20 after the cursor adapter was validated live against
# the real archive (start / poll / page / decimal precision / bytes scanned).
# Wiring it does not let anybody in: the target carrying this engine stays
# DISABLED until the archive's own completeness gate and the result-bucket
# deny policy land. What it stops is the engine failing closed, so the path
# can be exercised before it is opened.
# clickhouse: wired 2026-09-23 after the native path was validated live against
# ClickHouse Cloud (TLS, readonly=1 login, streaming with an early stop, type
# names, KILL QUERY allowed). Its targets are imported DISABLED; wiring only
# stops the engine failing closed, so the path can be exercised first.
WIRED_ENGINES = frozenset({"postgres", "mssql", "athena", "clickhouse"})


def is_executable(engine: str | None) -> bool:
    """True if the bot can actually run queries against this engine yet.
    Distinct from spec(): an engine may have safety data but no execution
    path. None/empty (legacy rows) read as postgres = executable."""
    return (engine or "postgres").strip().lower() in WIRED_ENGINES
