"""Static safety analysis for SQL submissions.

Responsibilities:

1. Allow multi-statement submissions (statements separated by `;`) but:
     - Each statement is classified independently (ro / rw / ddl / set).
     - All non-SET ("main") statements must classify to the SAME tier.
       Mixing read-only and write statements in one request is rejected
       (e.g. `SELECT 1; UPDATE t SET ...`) — the bot connects with one
       credential tier per request, and the user should split mixed
       intent into separate requests for clear admin review.
     - The first N statements may optionally be `SET LOCAL` directives
       on a per-cluster parameter allowlist (`bot_config.
       set_allowed_params`). Plain `SET` (without LOCAL) is rewritten
       to `SET LOCAL` automatically — transaction-scoped, undone on
       commit. SETs on parameters outside the allowlist are rejected
       with a specific error naming the offender.
     - SET, if present, must come BEFORE any main statement (no
       `SELECT ...; SET LOCAL work_mem = ...; SELECT ...`).

2. Restrict the leading word of each non-SET statement to a strict
   allow-list. Anything else is rejected with a friendly error. This is
   the layer that blocks `DO` / `CALL` / `COPY` / `LOCK` / `PREPARE` /
   cursors etc. — none have legitimate use in /sql and several are
   sandbox-escape vectors.

3. Reject CTE-DML — a top-level `WITH` whose body contains
   INSERT / UPDATE / DELETE / MERGE. Submit the DML as its own
   statement so admin reviews it at the correct permission tier.

4. Detect destructive statements (UPDATE / DELETE / DROP / TRUNCATE /
   ALTER / GRANT / REVOKE / INSERT / CREATE / REPLACE) so admin DMs
   can show a warning badge.

5. Hard-block UPDATE / DELETE without a WHERE clause and UPDATE /
   DELETE whose WHERE clause is trivially always-true.

6. Block `EXPLAIN ANALYZE` (which executes the wrapped statement).

`analyze()` returns a SafetyReport carrying per-statement classification
and a `rewritten_sql` payload — the SQL the bot should execute, with
`SET` -> `SET LOCAL` substitutions already applied. Callers (executor)
should iterate `report.statements` to run each one with its own
post-processing (CSV per SELECT, etc.).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import sqlparse
from sqlparse import lexer as _sqlparse_lexer
from sqlparse.exceptions import SQLParseError
from sqlparse.sql import Statement

from . import engines

# For a read-only engine (e.g. ClickHouse) only these leading words are
# accepted; everything else is rejected up front, before tier
# classification. Kept deliberately narrow (default-deny).
_READ_ONLY_LEADING = {"SELECT", "WITH"}

DESTRUCTIVE_KEYWORDS = {
    "UPDATE", "DELETE", "DROP", "TRUNCATE", "ALTER",
    "GRANT", "REVOKE", "INSERT", "CREATE", "REPLACE",
}

RW_KEYWORDS = {"INSERT", "UPDATE", "DELETE", "MERGE"}
DDL_KEYWORDS = {
    "CREATE", "ALTER", "DROP", "TRUNCATE", "COMMENT", "RENAME",
    "GRANT", "REVOKE",
    "VACUUM", "ANALYZE", "REINDEX", "CLUSTER", "REFRESH", "REASSIGN",
}

WHERE_REQUIRED_KEYWORDS = {"UPDATE", "DELETE"}

# ---------------------------------------------------------------------------
# Unrestricted mode: what still stops, and what asks first
# ---------------------------------------------------------------------------
# A super-admin runs without tier gates and without an approver, because they
# already hold unrestricted access to these databases through a desktop client.
# Routing that work through here buys an audit trail, not a restriction — so
# almost nothing is refused. Two narrow exceptions:
#
#   1. Statements that would silence the audit trail itself. The trail is the
#      entire reason this path exists; a statement that turns it off makes the
#      guarantee voluntary. This BLOCKS, in every mode.
#   2. Statements that destroy or rewrite in bulk. These are not refused, they
#      are confirmed — the operator says it out loud first.
#
# `DESTRUCTIVE_KEYWORDS` is deliberately NOT reused for (2): it includes CREATE,
# INSERT, ALTER and GRANT, so confirming on it would prompt for nearly every
# statement and the prompt would stop being read.
IRREVERSIBLE_LEADING = {"DROP", "TRUNCATE"}

# `ALTER TABLE ... DROP COLUMN|CONSTRAINT` drops data or a guarantee but leads
# with ALTER, so the leading-word rule above cannot see it.
_ALTER_DROPS_RE = re.compile(r"\bDROP\s+(COLUMN|CONSTRAINT)\b", re.IGNORECASE)

# Server settings that decide whether anything is logged at all. Matched on the
# PARAMETER name in an ALTER SYSTEM / ALTER DATABASE / ALTER ROLE ... SET|RESET.
# `log_` covers log_statement, log_min_duration_statement, log_destination and
# the rest; pgaudit is the audit extension's own namespace.
#
# PostgreSQL takes the name in quotes too, and each part of a two-part name on
# its own: `"log_statement"`, `"pgaudit.log"`, `"pgaudit"."log"`,
# `pgaudit . log`. Measured on PostgreSQL 17: `ALTER ROLE x SET "log_statement"
# = 'none'` changed the setting. A name written as `U&"..."` is refused in
# analyze() before this is a question.
_LOG_PARAM_RE = re.compile(
    r"""\bALTER\s+(?:SYSTEM|DATABASE|ROLE|USER)\b   # who is being reconfigured
        .*?                                         # object name, IN DATABASE…
        \b(?:SET|RESET)\s+
        (?P<param>"?(?:log_[a-z_]*|logging_collector)"?
                 |"?pgaudit"?\s*\.\s*"?[a-z_]*"?)""",
    re.IGNORECASE | re.VERBOSE | re.DOTALL)

# `ALTER SYSTEM RESET ALL` / `ALTER DATABASE x RESET ALL` reach the same place
# without naming a parameter.
_RESET_ALL_RE = re.compile(
    r"\bALTER\s+(?:SYSTEM|DATABASE|ROLE|USER)\b.*?\bRESET\s+ALL\b",
    re.IGNORECASE | re.DOTALL)


#: The refusal for `has_unicode_escape_identifier`.
_UNICODE_NAME_REFUSAL = (
    'A `U&"..."` name is blocked. PostgreSQL decodes the escapes in it, and '
    "QueryHub's parser does not. The two would read different names. Write "
    "the name directly.")

_NAME_CHAR = re.compile(r"[A-Za-z0-9_$\u0080-\uffff]")


def has_unicode_escape_identifier(sql: str | None) -> bool:
    """True when `sql` holds a PostgreSQL `U&"..."` name.

    PostgreSQL decodes the escapes: `U&"\\0071uery_to_xml"` is the name
    `query_to_xml`. sqlglot keeps the text as written, so each check that
    reads a name read another name. Measured on PostgreSQL 17: that call
    passed the function blocklist and returned a masked column as XML. The
    same form reaches a blocked schema and a logging parameter.

    PostgreSQL reads the form only when `u`, `&` and the quote touch and the
    `u` starts a word. `xu&"y"` and `u & "y"` are a bit-wise AND. The text is
    read with the sqlparse lexer: in a literal, a dollar-quoted body or a
    comment the same characters are text.
    """
    if not sql or '&"' not in sql:
        return False
    pos = 0
    for ttype, value in _sqlparse_lexer.tokenize(sql):
        if (ttype in sqlparse.tokens.String.Symbol and value.startswith('"')
                and sql[max(pos - 2, 0):pos].lower() == "u&"
                and not (pos >= 3 and _NAME_CHAR.match(sql[pos - 3]))):
            return True
        pos += len(value)
    return False

#: The refusal for `has_nested_block_comment`.
_NESTED_COMMENT_REFUSAL = (
    "`/*` inside a block comment is blocked. PostgreSQL and SQL Server count "
    "nested comments, and QueryHub's parser does not. The server could run "
    "text that the review read as a comment. Remove the inner `/*`.")


def has_nested_block_comment(sql: str | None) -> bool:
    """True when a block comment in `sql` holds another `/*`.

    PostgreSQL and SQL Server count nested block comments: `/* a /* b */ c */`
    is one comment. sqlparse and the strippers in this module end a comment at
    the first `*/`. With a second `/*` inside, the two readers disagree about
    which text is a comment. Measured on PostgreSQL 17:

        /* /* */ SELECT 1 -- /* */ */ DELETE FROM t

    This module read `SELECT 1` and a line comment. The server read one
    comment and `DELETE FROM t`, and deleted the rows. The statement count is
    one for both readers, so the count gate in analyze() cannot see it.

    The text is read as sqlparse reads it, because sqlparse is the reader that
    the checks trust. A `/*` in a literal, a quoted name, a dollar-quoted body
    or a line comment is not a comment token and opens nothing. A comment with
    no inner `/*` ends at the same place for both readers.

    An engine that does not nest comments is refused too. A text that needs
    the inner `/*` has no use, and one rule for each engine is one rule that
    cannot go wrong.
    """
    if not sql or "/*" not in sql:
        return False
    return any(ttype in sqlparse.tokens.Comment.Multiline and "/*" in value[2:]
               for ttype, value in _sqlparse_lexer.tokenize(sql))


def _silences_audit(sql: str) -> str | None:
    """The logging parameter this statement changes, or None.

    Read on the raw text rather than the parse tree: sqlparse does not model
    ALTER SYSTEM (it falls back to a generic Command), so there is no node to
    inspect. Text matching is the honest tool here, and it errs toward
    matching — a false positive costs one refused statement, a false negative
    costs the audit trail.
    """
    m = _LOG_PARAM_RE.search(sql)
    if m:
        # The name without its quotes and spaces: `"pgaudit" . "log"` is
        # `pgaudit.log`.
        return re.sub(r'["\s]', "", m.group("param")).lower()
    return "ALL" if _RESET_ALL_RE.search(sql) else None


# ClickHouse: a setting that turns off the server's own query log. A user,
# role or settings profile can carry it (`SETTINGS log_queries = 0`), and a
# query can too. Text match, for the reason in `_silences_audit`.
_CH_LOG_SETTING_RE = re.compile(
    r"\b(log_queries\w*|log_query_threads|log_query_views|log_processors_profiles"
    r"|log_profile_events)\s*=", re.IGNORECASE)

# ClickHouse: a statement that deletes or changes the server's own query and
# session logs.
_CH_LOG_TABLE_RE = re.compile(
    r"\b(?:DROP|TRUNCATE|ALTER|DELETE|RENAME|DETACH|EXCHANGE)\b[^;]*?"
    r"\bsystem\s*\.\s*`?(query_log|query_thread_log|query_views_log|session_log"
    r"|text_log|processors_profile_log)\b", re.IGNORECASE | re.DOTALL)

# ClickHouse: a password in the statement text. QueryHub keeps the text in its
# audit trail, so a CREATE USER or ALTER USER must give a hash. `IDENTIFIED BY`
# alone means a plaintext password, and so do the `*_password` methods.
_CH_PLAIN_PASSWORD_RE = re.compile(
    r"\bIDENTIFIED\s+(?:WITH\s+(?:plaintext_password|sha256_password"
    r"|double_sha1_password|bcrypt_password|scram_sha256_password)\s+)?BY\b",
    re.IGNORECASE)


def _clickhouse_blocker(sql: str) -> str | None:
    """What ClickHouse refuses for every user, super-admins included.

    Reads every statement, with comments and string literals blanked out. A
    text too large for sqlparse returns None here: the parse in `analyze`
    refuses it right after."""
    try:
        text = "\n".join(code_text(s) for s in sqlparse.split(sql or ""))
    except SQLParseError:
        return None
    m = _CH_LOG_SETTING_RE.search(text)
    if m:
        return (f"Changing the `{m.group(1).lower()}` logging setting is blocked "
                f"for every user, super-admins included. The audit trail is the "
                f"reason to run SQL through QueryHub. If you intend this change, "
                f"make it outside QueryHub.")
    m = _CH_LOG_TABLE_RE.search(text)
    if m:
        return (f"Changing or deleting `system.{m.group(1).lower()}` is blocked "
                f"for every user, super-admins included. That table is the "
                f"server's own audit trail.")
    if _CH_PLAIN_PASSWORD_RE.search(text):
        return ("This statement puts a password in the SQL text. QueryHub keeps "
                "the text in its audit trail. Give a hash instead: IDENTIFIED "
                "WITH sha256_hash BY '<hex>' SALT '<salt>'.")
    return None


# Strict allow-list for the leading word of a non-SET statement.
ALLOWED_LEADING = {
    # Read
    "SELECT", "WITH", "VALUES", "TABLE", "EXPLAIN", "SHOW",
    # DML
    "INSERT", "UPDATE", "DELETE", "MERGE",
    # DDL — schema
    "CREATE", "ALTER", "DROP", "TRUNCATE", "RENAME", "COMMENT",
    # DDL — permissions
    "GRANT", "REVOKE",
    # DDL — maintenance
    "VACUUM", "REINDEX", "ANALYZE", "CLUSTER", "REFRESH", "REASSIGN",
}

BANNED_LEADING_REASONS: dict[str, str] = {
    "DO":          "Procedural blocks (DO) are not allowed.",
    "CALL":        "Procedural blocks (CALL) are not allowed.",
    "COPY":        "COPY is not allowed. Use SELECT to read or INSERT to write.",
    "RESET":       "Session config (RESET) is not allowed.",
    "DISCARD":     "DISCARD is not allowed.",
    "BEGIN":       "Remove BEGIN. QueryHub runs your query in its own transaction.",
    "START":       "Remove START TRANSACTION. QueryHub runs your query in its own transaction.",
    "COMMIT":      "Remove COMMIT. QueryHub runs your query in its own transaction.",
    "END":         "Remove END. QueryHub runs your query in its own transaction.",
    "ROLLBACK":    "Remove ROLLBACK. QueryHub runs your query in its own transaction.",
    "SAVEPOINT":   "Savepoints are not allowed.",
    "RELEASE":     "RELEASE is not allowed.",
    "NOTIFY":      "Async messaging (NOTIFY) is not allowed.",
    "LISTEN":      "Async messaging (LISTEN) is not allowed.",
    "UNLISTEN":    "Async messaging (UNLISTEN) is not allowed.",
    "LOCK":        "Explicit LOCK is not allowed.",
    "DECLARE":     "Cursors (DECLARE) are not allowed.",
    "FETCH":       "Cursors (FETCH) are not allowed.",
    "MOVE":        "Cursors (MOVE) are not allowed.",
    "CLOSE":       "Cursors (CLOSE) are not allowed.",
    "PREPARE":     "Prepared statements (PREPARE) are not allowed.",
    "EXECUTE":     "Prepared statements (EXECUTE) are not allowed.",
    "DEALLOCATE":  "Prepared statements (DEALLOCATE) are not allowed.",
    "CHECKPOINT":  "CHECKPOINT is not allowed.",
    "SECURITY":    "SECURITY LABEL is not allowed.",
}

# The banned-leading list mixes two kinds of refusal, and only one of them is
# about permission.
#
#   CAPABILITY  — "you may not do this". A procedural block is the whole of
#                 what a DBA does in a desktop client: create a role if it is
#                 missing, backfill in a loop, guard a migration with an IF.
#                 Refusing it to a super-admin does not prevent the work, it
#                 just moves the work somewhere with no audit trail, which is
#                 the one outcome this product exists to avoid.
#
#   STRUCTURAL  — "this would break the gateway itself", and it is not a
#                 permission question at all:
#                   BEGIN/COMMIT/ROLLBACK in the middle of a script — the
#                     executor wraps the request in its own transaction; a
#                     COMMIT inside would end it early and take the
#                     roll-back-on-error guarantee (and the audited statement
#                     boundary) with it. A wrapper around the whole script is
#                     taken off instead (_unwrap_txn).
#                   RESET/DISCARD — would throw away the SET LOCAL hardening
#                     the same session just installed: the pinned search_path,
#                     the statement timeout, and the SET LOCAL ROLE elevation.
#                 These stay refused for everyone, super-admin included.
#
# So only the capability half lifts. LOCK, CHECKPOINT and SECURITY LABEL are
# capability refusals too, and they lift for a super-admin (operator,
# 2026-12-19). A LOCK needs a transaction, so it must share the request with
# the statements it protects. COPY reaches a server file or the client
# protocol, which the executor does not speak, so it stays refused.
#
# Savepoints, cursors, prepared statements and async messages lift for a
# super-admin too (operator, 2026-12-20). SAVEPOINT, RELEASE and ROLLBACK TO
# do not end QueryHub's transaction. Each request gets a new connection, so a
# cursor or a prepared statement exists only inside the request that created
# it: the text that EXECUTE or FETCH runs is in the same request, and
# ast_safety checks the query of each cursor and PREPARE. A plain ROLLBACK
# stays refused (_PG_ROLLBACK_TO_RE).
#
# The list is per engine: `engines.EngineSpec.super_admin_leading`, which
# analyze() reads. This constant is the PostgreSQL list, kept for code that
# imports it.
SUPER_ADMIN_LEADING: frozenset[str] = frozenset({
    "DO", "CALL", "LOCK", "CHECKPOINT", "SECURITY",
    "SAVEPOINT", "RELEASE", "DECLARE", "FETCH", "MOVE", "CLOSE",
    "PREPARE", "EXECUTE", "DEALLOCATE", "NOTIFY", "LISTEN", "UNLISTEN"})

# The one ROLLBACK a super-admin may write in the middle of a script: back to
# a savepoint. It undoes the statements after the savepoint and keeps the
# transaction open. Checked on the code text (no comments).
_PG_ROLLBACK_TO_RE = re.compile(
    r'^ROLLBACK(?:\s+(?:WORK|TRANSACTION))?\s+TO\s+(?:SAVEPOINT\s+)?'
    r'(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")$', re.IGNORECASE)

# PostgreSQL statements that work only next to other statements of the same
# request. QueryHub opens a new connection for each request, so alone they
# have nothing to work on: no transaction to keep, no cursor to read, no
# prepared statement to run.
_PG_NEEDS_COMPANY = frozenset({"SAVEPOINT", "RELEASE", "ROLLBACK", "DECLARE",
                               "FETCH", "MOVE", "CLOSE", "PREPARE", "EXECUTE",
                               "DEALLOCATE"})
_NEEDS_COMPANY_MSG = (
    "{word} works only together with other statements in the same request. "
    "QueryHub opens a new connection for each request, so it cannot use "
    "anything from an earlier request.")
# In the session of a web editor tab (tab_session.py) a cursor WITH HOLD and a
# prepared statement stay for the next run, so these can run alone. Each run
# still ends its transaction: a lone SAVEPOINT, RELEASE, ROLLBACK or a cursor
# without WITH HOLD has nothing to work on in the next run.
_PG_ALONE_IN_SESSION = frozenset({"FETCH", "MOVE", "CLOSE", "PREPARE",
                                  "EXECUTE", "DEALLOCATE"})
_NEEDS_COMPANY_SESSION_MSG = (
    "{word} works only together with other statements in the same request. "
    "Each run ends with COMMIT or ROLLBACK, so the next run in this tab "
    "cannot use it. A cursor that you want to read in a later run needs "
    "WITH HOLD.")
# PostgreSQL statements that need a transaction block. A super-admin's script
# with VACUUM or CREATE INDEX CONCURRENTLY runs in autocommit, where they fail.
_PG_NEEDS_TXN = frozenset({"LOCK", "SAVEPOINT", "RELEASE", "ROLLBACK", "DECLARE"})
_PG_WITH_HOLD_RE = re.compile(r"\bCURSOR\s+WITH\s+HOLD\b", re.IGNORECASE)
_NEEDS_TXN_IN_SCRIPT_MSG = (
    "This script holds a statement that cannot run in a transaction, for "
    "example VACUUM or CREATE INDEX CONCURRENTLY. So QueryHub runs it without "
    "a transaction, and {word} needs one. Submit the two parts as separate "
    "requests.")

# Statements PostgreSQL refuses inside a transaction block. The executor runs
# one of them alone in autocommit. A super-admin's script that holds one runs
# in autocommit, one statement at a time. Anyone else's goes to the DBA team.
TXN_INCOMPATIBLE_RE = re.compile(
    r"\bCONCURRENTLY\b"
    r"|\bVACUUM\b"
    r"|\bCREATE\s+DATABASE\b"
    r"|\bDROP\s+DATABASE\b"
    r"|\bCREATE\s+TABLESPACE\b"
    r"|\bDROP\s+TABLESPACE\b"
    r"|\bALTER\s+SYSTEM\b",
    re.IGNORECASE,
)


def _pg_session_statement_blocker(mains: list, wrapped: bool,
                                  session: bool = False) -> str:
    """Why a super-admin's savepoint, cursor or prepared statement cannot run
    in this request, or "". LOCK keeps its own check and message.

    `session`: the request runs in the session of its editor tab, so a cursor
    WITH HOLD or a prepared statement of an earlier run is still there."""
    words = [st.leading for st in mains]
    if len(mains) == 1 and words[0] in _PG_NEEDS_COMPANY:
        if not session:
            return _NEEDS_COMPANY_MSG.format(word=words[0])
        alone_ok = (words[0] in _PG_ALONE_IN_SESSION or (
            words[0] == "DECLARE"
            and _PG_WITH_HOLD_RE.search(code_text(mains[0].raw))))
        if not alone_ok:
            return _NEEDS_COMPANY_SESSION_MSG.format(word=words[0])
    if wrapped or not any(is_txn_incompatible(st.rewritten) for st in mains):
        return ""
    for st in mains:
        if st.leading in _PG_NEEDS_TXN and not (
                st.leading == "DECLARE" and _PG_WITH_HOLD_RE.search(code_text(st.raw))):
            return _NEEDS_TXN_IN_SCRIPT_MSG.format(word=st.leading)
    return ""


def is_txn_incompatible(sql: str) -> bool:
    """True when the code of `sql` (no comments, no string literals) holds a
    statement that cannot run in a transaction block."""
    return bool(TXN_INCOMPATIBLE_RE.search(code_text(sql)))


_SCRIPT_AUTOCOMMIT_COST = (
    "This script holds a statement that cannot run in a transaction, for "
    "example VACUUM or CREATE INDEX CONCURRENTLY. QueryHub runs each statement "
    "on its own and commits it. If one statement fails, the statements before "
    "it stay committed.")

# A super-admin's script in BEGIN ... COMMIT or BEGIN ... ROLLBACK, on every
# engine (operator request, 2026-12-20: an exception for super-admins, with
# the same rule on all engines). QueryHub runs a multi-statement request in one
# transaction already on PostgreSQL and SQL Server. So the wrapper is taken
# off, and the inner statements run in QueryHub's own transaction, which then
# commits or rolls back as the script says. ClickHouse and Athena have no
# transactions: BEGIN ... COMMIT asks first and runs each statement on its
# own, and BEGIN ... ROLLBACK is refused, because nothing can undo it there.
# BEGIN or COMMIT anywhere else is still refused: a COMMIT in the middle would
# end QueryHub's transaction early.
_TXN_WORDS = {
    # engine: (begin, commit, rollback). On SQL Server a plain BEGIN starts a
    # statement block and END closes one, so only the TRAN forms count there.
    "postgres": (
        r"^(?:BEGIN(?:\s+(?:WORK|TRANSACTION))?|START\s+TRANSACTION)$",
        r"^(?:COMMIT|END)(?:\s+(?:WORK|TRANSACTION))?$",
        r"^(?:ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?$"),
    "mssql": (
        r"^BEGIN\s+TRAN(?:SACTION)?(?:\s+\w+)?$",
        r"^COMMIT(?:\s+(?:WORK|TRAN(?:SACTION)?(?:\s+\w+)?))?$",
        r"^ROLLBACK(?:\s+(?:WORK|TRAN(?:SACTION)?(?:\s+\w+)?))?$"),
    "clickhouse": (
        r"^BEGIN(?:\s+TRANSACTION)?$",
        r"^COMMIT$",
        r"^ROLLBACK$"),
    "athena": (
        r"^(?:BEGIN(?:\s+(?:WORK|TRANSACTION))?|START\s+TRANSACTION)$",
        r"^COMMIT(?:\s+WORK)?$",
        r"^ROLLBACK(?:\s+WORK)?$"),
}
_TXN_RES = {engine: tuple(re.compile(r, re.IGNORECASE) for r in rs)
            for engine, rs in _TXN_WORDS.items()}
# Engines where QueryHub runs a request in one transaction.
_TXN_ENGINES = frozenset({"postgres", "mssql"})
_TXN_WRAP_OPTIONS_MSG = (
    "Write BEGIN without options. QueryHub runs the script in one transaction "
    "with the default isolation level. To use another level, put "
    "`SET TRANSACTION ISOLATION LEVEL ...` after BEGIN.")
_TXN_WRAP_END_MSG = (
    "A script that starts with BEGIN must end with COMMIT or ROLLBACK. "
    "QueryHub runs the statements between them in one transaction.")
_TXN_WRAP_EMPTY_MSG = "There is no statement between BEGIN and the end of the script."
_TXN_WRAP_INCOMPATIBLE_MSG = (
    "This script holds a statement that cannot run in a transaction, for "
    "example VACUUM or CREATE INDEX CONCURRENTLY. Remove BEGIN and COMMIT. "
    "Then QueryHub runs each statement on its own.")
_TXN_WRAP_ROLLBACK_NOTE = (
    "The script ends with ROLLBACK. QueryHub runs every statement and then "
    "rolls back all changes. Sequence values that the script used stay used.")
_TXN_WRAP_NO_TXN_COST = (
    "This engine has no transactions. QueryHub runs each statement on its "
    "own. If one statement fails, the statements before it stay done.")
_TXN_WRAP_NO_ROLLBACK_MSG = (
    "This engine has no transactions, so QueryHub cannot roll back the "
    "statements. Remove BEGIN and ROLLBACK.")


# SQL Server: sqlparse reads BEGIN as the start of a BEGIN ... END block, so
# it does not split `BEGIN TRAN; ...; COMMIT;` into statements. The wrapper is
# taken off the TEXT before parsing instead. A transaction name may follow on
# the same line only.
_MSSQL_STMT_WORDS = (r"(?:SELECT|INSERT|UPDATE|DELETE|MERGE|WITH|CREATE|ALTER|"
                     r"DROP|TRUNCATE|GRANT|REVOKE|DENY|EXEC|EXECUTE|SET|DECLARE)\b")
_MSSQL_TXN_HEAD_RE = re.compile(
    r"\A\s*(?:(?:--[^\n]*(?:\n|\Z)|/\*.*?\*/)\s*)*"
    r"BEGIN[ \t]+TRAN(?:SACTION)?"
    rf"(?:[ \t]+(?!{_MSSQL_STMT_WORDS})[A-Za-z_@#][\w@#$]*)?"
    r"[ \t]*(?:;|\n|\Z)",
    re.IGNORECASE | re.DOTALL)
_MSSQL_TXN_TAIL_RE = re.compile(
    r"(?:\A|;|\n)\s*(?P<end>COMMIT|ROLLBACK)"
    r"(?:[ \t]+(?:WORK|TRAN(?:SACTION)?(?:[ \t]+[A-Za-z_@#][\w@#$]*)?))?"
    r"[ \t]*;?\s*(?:--[^\n]*\s*)*\Z",
    re.IGNORECASE)


def _mssql_unwrap_txn_text(sql: str) -> tuple[str, str, str]:
    """Take BEGIN TRAN ... COMMIT / ROLLBACK off a SQL Server script's text.

    Returns (sql, wrapper, error), as `_unwrap_txn` does for statements.
    """
    head = _MSSQL_TXN_HEAD_RE.match(sql)
    if not head:
        return sql, "", ""
    rest = sql[head.end():]
    tail = _MSSQL_TXN_TAIL_RE.search(rest)
    if not tail:
        return sql, "", _TXN_WRAP_END_MSG
    inner = rest[:tail.start()].strip()
    if not code_text(inner).strip(" ;\n\t"):
        return sql, "", _TXN_WRAP_EMPTY_MSG
    return inner, ("commit" if tail.group("end").upper() == "COMMIT"
                   else "rollback"), ""


# ---------------------------------------------------------------------------
# SQL Server: a super-admin's batches and control flow (operator, 2026-12-20)
# ---------------------------------------------------------------------------
# GO is not T-SQL. SSMS and sqlcmd split a script at each line that holds only
# GO (with an optional repeat count) and send each part as its own batch.
# IF, WHILE, BEGIN ... END and TRY ... CATCH are T-SQL, but sqlparse keeps a
# whole block as one statement. For the checks, each block becomes a flat list
# of parts: the condition of an IF or a WHILE becomes `SELECT 1 WHERE <cond>`,
# and each statement in a body is a part of its own. So every rule below sees
# every statement and every condition. The server still gets the batch as it
# was written.

@dataclass
class MssqlBatch:
    """One batch of a super-admin's SQL Server script, as the executor sends it.

    `first` and `count` select its parts in SafetyReport.statements. `one`: the
    batch goes to the server whole (it declares a variable or has control
    flow); otherwise each part runs as a batch of its own. `limit`: the most
    statements the server may count in the batch (stmt_guard). `repeat`: the
    count after GO."""
    text: str
    first: int
    count: int
    one: bool
    limit: int
    repeat: int = 1


_GO_MAX_REPEAT = 1000
_GO_REPEAT_MSG = f"GO can repeat a batch at most {_GO_MAX_REPEAT} times."
_TS_CONTROL = frozenset({"IF", "WHILE", "ELSE", "BEGIN", "END", "BREAK",
                         "CONTINUE", "RETURN"})
# Words that start a statement. A condition ends at the first of these that
# stands outside parentheses.
_TS_STATEMENT_START = frozenset({
    "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "EXEC", "EXECUTE",
    "PRINT", "SET", "DECLARE", "RAISERROR", "THROW", "DROP", "CREATE", "ALTER",
    "TRUNCATE", "GRANT", "REVOKE", "DENY", "DBCC", "OPEN", "FETCH", "CLOSE",
    "DEALLOCATE", "BULK", "WAITFOR", "USE", "SAVE", "COMMIT", "ROLLBACK",
    "RECONFIGURE", "KILL", "BACKUP", "RESTORE", "SHUTDOWN", "GOTO"})
# A batch that defines a module: its BEGIN ... END is the body text, which the
# server stores and does not run now.
_TS_MODULE_RE = re.compile(
    r"^\s*(?:CREATE(?:\s+OR\s+ALTER)?|ALTER)\s+"
    r"(?:PROC|PROCEDURE|FUNCTION|TRIGGER|VIEW)\b", re.IGNORECASE)


def _mssql_split_go(sql: str) -> tuple[list[tuple[str, int]], str]:
    """The batches of a script and their repeat counts, split at GO lines.

    Returns (batches, error). A GO inside a comment or a string literal is not a
    separator."""
    from sqlparse import lexer
    batches: list[tuple[str, int]] = []
    buf: list[str] = []
    line_start = 0
    line_words: list[str] = []

    def end_line() -> str:
        nonlocal buf, line_start, line_words
        words, err = line_words, ""
        line_words = []
        if words and words[0].upper() == "GO" and (
                len(words) == 1 or (len(words) == 2 and words[1].isdigit())):
            repeat = int(words[1]) if len(words) == 2 else 1
            if not 1 <= repeat <= _GO_MAX_REPEAT:
                err = _GO_REPEAT_MSG
            batches.append(("".join(buf[:line_start]), repeat))
            buf = []
        line_start = len(buf)
        return err

    for ttype, value in lexer.tokenize(sql):
        buf.append(value)
        if ttype in sqlparse.tokens.Comment or ttype in sqlparse.tokens.String:
            if value.endswith("\n") and ttype in sqlparse.tokens.Comment:
                err = end_line()
                if err:
                    return [], err
            elif ttype in sqlparse.tokens.String:
                line_words.append("'")      # not a GO line
            continue
        if "\n" in value:
            err = end_line()
            if err:
                return [], err
        elif value.strip():
            line_words.extend(value.split())   # sqlparse reads "GO 3" as one token
    err = end_line()
    if err:
        return [], err
    if buf:
        batches.append(("".join(buf), 1))
    return [(t, r) for t, r in batches if code_text(t).strip(" \t\r\n;")], ""


def _mssql_flatten(batch: str) -> tuple[list[str], int]:
    """The parts of one batch for the checks, and the count of its control
    words. No control words: the statements as sqlparse splits them."""
    from sqlparse import lexer
    toks = [(t, v) for t, v in lexer.tokenize(batch)
            if t not in sqlparse.tokens.Comment]
    parts: list[str] = []
    cur: list[str] = []
    cond = False
    depth = case = control = 0

    def word(i: int) -> str:
        # The first word: sqlparse reads "IF EXISTS" as one keyword token.
        t, v = toks[i]
        if not (t in sqlparse.tokens.Keyword or t in sqlparse.tokens.Name) or not v.strip():
            return ""
        return v.split()[0].upper()

    def next_word(i: int) -> tuple[int, str]:
        j = i + 1
        while j < len(toks) and not toks[j][1].strip():
            j += 1
        return (j, word(j)) if j < len(toks) else (j, "")

    def flush() -> None:
        nonlocal cur, cond
        text = "".join(cur).strip()
        if text:
            parts.append(text)
        cur, cond = [], False

    i = 0
    while i < len(toks):
        _, v = toks[i]
        w = word(i)
        empty = not "".join(cur).strip()
        if v == "(":
            depth += 1
        elif v == ")":
            depth -= 1
        elif depth == 0 and v == ";":
            flush()
            i += 1
            continue
        elif depth == 0 and w == "CASE":
            case += 1
        elif depth == 0 and w == "END" and case:
            case -= 1
        elif depth == 0 and w in _TS_CONTROL and case == 0:
            j, nxt = next_word(i)
            if w == "BEGIN" and nxt in ("TRAN", "TRANSACTION", "DISTRIBUTED"):
                pass                        # a transaction, refused later
            elif w in ("IF", "WHILE") and not (empty or cond):
                pass                        # DROP TABLE IF EXISTS
            elif w in ("BREAK", "CONTINUE", "RETURN") and not (empty or cond):
                pass
            else:
                flush()
                control += 1
                if w in ("BEGIN", "END") and nxt in ("TRY", "CATCH"):
                    i = j                   # BEGIN TRY / END CATCH
                if w in ("IF", "WHILE"):
                    cur, cond = ["SELECT 1 WHERE "], True
                rest = v.split(None, 1)
                if len(rest) == 2 and i != j:
                    cur.append(rest[1])     # IF EXISTS: EXISTS is the condition
                i += 1
                continue
        elif depth == 0 and cond and w in _TS_STATEMENT_START:
            flush()
        cur.append(v)
        i += 1
    flush()
    if not control:
        return [str(s).strip().rstrip(";").strip() for s in sqlparse.parse(batch)
                if _has_real_tokens(s)], 0
    return parts, control


def _mssql_plan(sql: str) -> tuple[list[MssqlBatch], list[str], str]:
    """A super-admin's SQL Server script as batches, and the flat parts that
    the checks read. Returns (batches, parts, error)."""
    texts, err = _mssql_split_go(sql)
    if err:
        return [], [], err
    batches: list[MssqlBatch] = []
    parts: list[str] = []
    for text, repeat in texts:
        if _TS_MODULE_RE.match(code_text(text)):
            mine, control = [text.strip().rstrip(";").strip()], 0
        else:
            mine, control = _mssql_flatten(text)
        if not mine:
            continue
        declares = any(re.match(r"\s*DECLARE\b", code_text(p), re.I) for p in mine)
        batches.append(MssqlBatch(text=text.strip(), first=len(parts),
                                  count=len(mine), one=bool(control or declares),
                                  limit=len(mine) + control, repeat=repeat))
        parts.extend(mine)
    return batches, parts, ""


# SQL Server statements that cannot run in a user transaction (measured on
# SQL Server 2022: errors 226, 574 and the shrink refusal). A super-admin's
# script that holds one runs in autocommit, one statement at a time.
_MSSQL_TXN_INCOMPATIBLE_RE = re.compile(
    r"^\s*(?:RECONFIGURE\b|(?:CREATE|ALTER|DROP)\s+DATABASE\b"
    r"|DBCC\s+SHRINK(?:FILE|DATABASE)\b)", re.IGNORECASE)
_MSSQL_AUTOCOMMIT_COST = (
    "This script holds a statement that cannot run in a transaction, for "
    "example RECONFIGURE or CREATE DATABASE. QueryHub runs each statement on "
    "its own and commits it. If one statement fails, the statements before it "
    "stay committed.")
_MSSQL_AUTOCOMMIT_WRAP_MSG = (
    "This script holds a statement that cannot run in a transaction, for "
    "example RECONFIGURE or CREATE DATABASE. Remove BEGIN TRAN and COMMIT. "
    "Then QueryHub runs each statement on its own.")
_MSSQL_AUTOCOMMIT_SAVE_MSG = (
    "This script holds a statement that cannot run in a transaction, for "
    "example RECONFIGURE or CREATE DATABASE. So QueryHub runs it without a "
    "transaction, and SAVE TRANSACTION needs one. Submit the two parts as "
    "separate requests.")
_MSSQL_IMPLICIT_TXN_MSG = (
    "SET IMPLICIT_TRANSACTIONS is not allowed. QueryHub runs the request in "
    "its own transaction, and this option would change when it commits.")
_MSSQL_ROLLBACK_TRAN_RE = re.compile(
    r"^ROLLBACK\s+TRAN(?:SACTION)?\s+(?P<name>[A-Za-z_#][\w@#$]*|\[[^\]]+\]|@\w+)$",
    re.IGNORECASE)
_MSSQL_SAVE_TRAN_RE = re.compile(
    r"^\s*SAVE\s+TRAN(?:SACTION)?\s+(?P<name>[A-Za-z_#][\w@#$]*|\[[^\]]+\]|@\w+)",
    re.IGNORECASE)


def _txn_control_text(stmt: Statement) -> str:
    """The code of one statement, without comments, the semicolon and extra
    spaces, for the BEGIN / COMMIT / ROLLBACK check."""
    return " ".join(code_text(stmt.value).replace(";", " ").split())


def _unwrap_txn(statements: list, engine: str = "postgres") -> tuple[list, str, str]:
    """Take a BEGIN ... COMMIT or BEGIN ... ROLLBACK wrapper off a script.

    Returns (statements, wrapper, error). `wrapper` is "commit", "rollback"
    or "" when the script does not start with BEGIN. `error` is a blocker.
    """
    res = _TXN_RES.get(engine)
    real = [s for s in statements if _first_word_from_statement(s) is not None]
    if res is None or not real:
        return statements, "", ""
    begin_re, commit_re, rollback_re = res
    lead = (_first_word_from_statement(real[0]) or "").upper()
    first = _txn_control_text(real[0])
    if lead not in ("BEGIN", "START"):
        return statements, "", ""
    if not begin_re.match(first):
        # A T-SQL BEGIN ... END block is not a transaction: leave it to the
        # rules below. Everywhere else a BEGIN with options is refused here.
        if engine == "mssql" and not re.match(r"^BEGIN\s+TRAN", first, re.IGNORECASE):
            return statements, "", ""
        return statements, "", _TXN_WRAP_OPTIONS_MSG
    last = _txn_control_text(real[-1]) if len(real) > 1 else ""
    if commit_re.match(last):
        wrapper = "commit"
    elif rollback_re.match(last):
        wrapper = "rollback"
    else:
        return statements, "", _TXN_WRAP_END_MSG
    inner = real[1:-1]
    if not inner:
        return statements, "", _TXN_WRAP_EMPTY_MSG
    return inner, wrapper, ""


# A super-admin's PostgreSQL script with transaction control in the middle
# (operator, 2026-12-20: allow COMMIT in the middle of a script). For example
# `BEGIN; UPDATE a; COMMIT; BEGIN; UPDATE b; ROLLBACK;`. The script runs in
# autocommit, as in a desktop client: a statement outside a block commits at
# once, and each block commits or rolls back as it says. Every block must end
# in the same request, so no transaction stays open after it.
# BEGIN without options, as for the wrapper: sqlparse reads `BEGIN <options>`
# as the start of a block, and sqlglot cannot read transaction options.
_PG_SEG_BEGIN_RE = re.compile(
    r"^(?:BEGIN(?:\s+(?:WORK|TRANSACTION))?|START\s+TRANSACTION)$", re.IGNORECASE)
_TXN_SEG_NESTED_MSG = ("This script has BEGIN inside an open transaction. End "
                       "the transaction with COMMIT or ROLLBACK first.")
_TXN_SEG_NO_BEGIN_MSG = ("This script has COMMIT or ROLLBACK with no open "
                         "transaction. Put BEGIN before the statements.")
_TXN_SEG_OPEN_MSG = ("This script ends with an open transaction. End it with "
                     "COMMIT or ROLLBACK. QueryHub does not keep a transaction "
                     "open after a request.")
_TXN_SEG_INCOMPATIBLE_MSG = (
    "A statement inside BEGIN ... COMMIT cannot run in a transaction block, "
    "for example VACUUM or CREATE INDEX CONCURRENTLY. Move it out of the block.")
_TXN_SEG_LOCK_MSG = ("LOCK works only inside a transaction. Put it between "
                     "BEGIN and COMMIT.")
_TXN_SEGMENTS_COST = (
    "This script has COMMIT or ROLLBACK in the middle. QueryHub runs it in "
    "autocommit: a statement outside BEGIN ... COMMIT commits at once, and each "
    "block commits or rolls back as the script says. If a statement fails, the "
    "work committed before it stays, and an open block rolls back.")


def pg_txn_control_kind(text: str) -> str:
    """'begin', 'commit', 'rollback' or '' for one PostgreSQL statement's code."""
    _, commit_re, rollback_re = _TXN_RES["postgres"]
    if _PG_SEG_BEGIN_RE.match(text):
        return "begin"
    if commit_re.match(text):
        return "commit"
    if rollback_re.match(text):
        return "rollback"
    return ""


def _pg_txn_segments(statements: list) -> tuple[dict[int, str], str]:
    """Find transaction control in the middle of a PostgreSQL script.

    Returns ({id(statement): kind}, error). The dict is empty when the script
    has no transaction control, or only one BEGIN ... COMMIT / ROLLBACK
    around all of it (`_unwrap_txn` handles that form)."""
    real = [st for st in statements if _first_word_from_statement(st) is not None]
    kinds = [pg_txn_control_kind(_txn_control_text(st)) for st in real]
    controls = [i for i, k in enumerate(kinds) if k]
    if not controls:
        return {}, ""
    if kinds[0] == "begin" and (controls == [0] or (
            controls == [0, len(real) - 1] and kinds[-1] in ("commit", "rollback"))):
        # One wrapper around the script, or a BEGIN with no end: _unwrap_txn
        # takes it off or says what is missing.
        return {}, ""
    open_block = False
    for st, kind in zip(real, kinds):
        if kind == "begin":
            if open_block:
                return {}, _TXN_SEG_NESTED_MSG
            open_block = True
        elif kind:
            if not open_block:
                return {}, _TXN_SEG_NO_BEGIN_MSG
            open_block = False
        elif open_block and is_txn_incompatible(st.value):
            return {}, _TXN_SEG_INCOMPATIBLE_MSG
        elif (not open_block and (_first_word_from_statement(st) or "").upper()
              == "LOCK"):
            return {}, _TXN_SEG_LOCK_MSG
    if open_block:
        return {}, _TXN_SEG_OPEN_MSG
    return {id(st): k for st, k in zip(real, kinds) if k}, ""


# What a ClickHouse super-admin reads instead of "this engine is read-only"
# for a statement that QueryHub does not run there.
_CH_SUPER_MSG: dict[str, str] = {
    "SET": ("On ClickHouse, give a setting in a SETTINGS clause at the end of "
            "the statement, for example `SELECT ... SETTINGS max_threads = 8`."),
    "USE": ("On ClickHouse, name the database in the table name, for example "
            "`SELECT * FROM db.t`."),
    "BACKUP": ("BACKUP is not available in QueryHub. Use the backups of the "
               "ClickHouse Cloud console."),
    "RESTORE": ("RESTORE is not available in QueryHub. Use the backups of the "
                "ClickHouse Cloud console."),
}

_LOCK_ALONE_MSG = ("LOCK works only inside a transaction. Put it in the same "
                   "request as the statements that need the lock.")

# ---------------------------------------------------------------------------
# SQL Server: a super-admin's EXEC
# ---------------------------------------------------------------------------
_MSSQL_EXEC_LEADING: frozenset[str] = frozenset({"EXEC", "EXECUTE"})

# System procedures that only read the catalog. Called bare or as `sys.<name>`,
# they run at the `ro` tier. Measured on SQL Server 2022: the read-only login
# (db_datareader with DENY EXECUTE, deploy/grant_mssql.sql) can run sp_help,
# sp_helpindex and sys.sp_columns. Every other EXEC is `ddl`.
MSSQL_READ_ONLY_PROCS: frozenset[str] = frozenset({
    "sp_help", "sp_helpindex", "sp_helptext", "sp_helpconstraint",
    "sp_columns", "sp_tables", "sp_pkeys", "sp_fkeys", "sp_statistics",
    "sp_stored_procedures", "sp_sproc_columns", "sp_spaceused", "sp_depends",
    "sp_describe_first_result_set", "sp_who", "sp_who2", "sp_lock",
})

# `EXECUTE AS ...` changes the security context of the session.
_EXEC_AS_RE = re.compile(r"^\s*EXEC(?:UTE)?\s+AS\b", re.IGNORECASE)

# A system procedure (`sp_`, `xp_`) runs only when it is on the read-only list
# above. Several others run a string as SQL in every table or database
# (sp_MSforeachtable, sp_MSforeachdb), add a linked server or leave SQL
# (sp_execute_external_script). An allow-list keeps a new one out by default.
_MSSQL_SYSTEM_PREFIXES: tuple[str, ...] = ("sp_", "xp_")

_EXEC_AS_MSG = ("EXECUTE AS is not allowed. It changes the security context of "
                "the session.")
_EXEC_DYNAMIC_MSG = ("Dynamic SQL (EXEC of a string or sp_executesql) is not "
                     "allowed. Submit the statement itself.")
_EXEC_OTHER_DB_MSG = ("EXEC of a procedure on a linked server is not allowed. "
                      "Use at most database.schema.procedure.")
# System procedures that run SQL text from a string, which nobody reviews, or
# that add a linked server. Every other system procedure is open to a
# super-admin (operator, 2026-12-20).
_MSSQL_REFUSED_SYSTEM_PROCS: frozenset[str] = frozenset({
    "sp_msforeachtable", "sp_msforeachdb", "sp_sqlexec", "sp_executesql",
    "sp_addlinkedserver", "sp_addlinkedsrvlogin", "sp_addserver"})
_EXEC_EMPTY_PART_MSG = ("Write each part of the procedure name, for example "
                        "otherdb.dbo.procedure. QueryHub cannot check a name "
                        "with an empty part.")
_EXEC_AT_MSG = "EXEC ... AT (a linked server) is not allowed."
_EXEC_SYSTEM_MSG = ("`{name}` is not allowed. It runs SQL text that nobody "
                    "reviewed, or it adds a linked server.")

# ---------------------------------------------------------------------------
# SQL Server: a super-admin's KILL
# ---------------------------------------------------------------------------
# The SQL Server form of pg_terminate_backend. Only one form is accepted:
# `KILL <session id>`, with an optional semicolon, as the only statement of the
# request. The other forms (KILL 'uow', KILL ... WITH STATUSONLY, KILL STATS
# JOB, KILL QUERY NOTIFICATION SUBSCRIPTION) stay refused. The executor builds
# the statement again from the number, so the text that runs is exactly
# `KILL <n>`.
_MSSQL_KILL_RE = re.compile(r"^\s*KILL\s+([0-9]{1,5})\s*;?\s*$", re.IGNORECASE)

#: The highest session id that SQL Server gives out (a smallint).
_MSSQL_MAX_SPID = 32767

_KILL_FORM_MSG = ("Only `KILL <session id>` is allowed, for example `KILL 53;`. "
                  "Other KILL forms are not allowed.")
_KILL_ALONE_MSG = ("Send KILL as the only statement of the request. Send the "
                   "other statements in a different request.")


def mssql_kill_spid(sql: str) -> int | None:
    """The session id of `KILL <n>` (one statement, comments ignored), or
    None for any other text. 0 and values above a smallint are None."""
    m = _MSSQL_KILL_RE.match(_strip_sql_comments(sql or ""))
    if not m:
        return None
    spid = int(m.group(1))
    return spid if 0 < spid <= _MSSQL_MAX_SPID else None


def _kill_cost(spid: int) -> str:
    """The confirmation a super-admin reads before a KILL."""
    return (f"This runs KILL {spid}. SQL Server ends session {spid} and rolls "
            f"back its open transaction. The uncommitted data is lost.")


def _exec_tokens(sql: str, dialect: str) -> list:
    """The tokens of `sql` as SQL Server reads them: comments are dropped, and
    a bracketed or quoted name is one IDENTIFIER token. Empty on a token
    error, which the parse below refuses anyway."""
    import sqlglot
    try:
        return list(sqlglot.Dialect.get_or_raise(dialect).tokenize(sql))
    except Exception:
        return []


def _exec_has_at(tokens: list) -> bool:
    """True when an unquoted word AT stands on its own: `EXEC p AT srv`. The
    parser drops the AT clause, so the tokens are the only place to see it.
    `@at` (a parameter), `x.at` (a name part) and `[at]` (a quoted name) are
    not it. Measured on sqlglot 30.14: `@at` is PARAMETER then VAR, `[at]` is
    IDENTIFIER, and a comment between AT and the server name is dropped."""
    for i, t in enumerate(tokens):
        if t.token_type.name != "VAR" or t.text.upper() != "AT":
            continue
        prev = tokens[i - 1].token_type.name if i else ""
        if prev not in ("PARAMETER", "DOT"):
            return True
    return False


def _exec_has_empty_part(tokens: list) -> bool:
    """True for `db..proc`: two dots in a row name a database with the default
    schema. The parser keeps only two name parts for it."""
    return any(a.token_type.name == "DOT" and b.token_type.name == "DOT"
               for a, b in zip(tokens, tokens[1:]))
_EXEC_UNREADABLE_MSG = ("QueryHub cannot read this EXEC statement. Options such "
                        "as WITH RESULT SETS are not allowed.")


# sp_configure options that a super-admin may not change: each one opens a
# way to run code on the server or to reach another server, the same line
# that keeps xp_cmdshell and OPENROWSET refused.
_SP_CONFIGURE_REFUSED = frozenset({
    "xp_cmdshell", "ole automation procedures", "clr enabled",
    "clr strict security", "external scripts enabled",
    "ad hoc distributed queries"})
_SP_CONFIGURE_OPTION_RE = re.compile(r"sp_configure\s+N?'([^']*)'", re.IGNORECASE)
_SP_CONFIGURE_REFUSED_MSG = (
    "sp_configure '{option}' is not allowed. This option lets the server run "
    "code or reach another server.")


def _mssql_exec_blockers(stmt: Statement, spec: engines.EngineSpec,
                         engine: str) -> tuple[list[str], str]:
    """The refusals and the tier for a super-admin's EXEC on SQL Server.

    Returns (blockers, tier). An empty blocker list means the statement may
    run at `tier`.

    The statement must be one call of a named procedure in the target
    database. Each refusal below keeps a rule that holds for every other
    statement: the reviewed text is the text that runs (no dynamic SQL), the
    session keeps its own login (no EXECUTE AS), and the request stays in the
    approved database on the approved server (no other database, no linked
    server). The procedures on the engine's blocklist reach the server outside
    SQL (xp_cmdshell, sp_configure, ...), so they stay refused too.
    """
    import sqlglot
    from sqlglot import exp

    stripped = _stripped_body(stmt)
    if _EXEC_AS_RE.match(stripped):
        return [_EXEC_AS_MSG], "ddl"

    try:
        parsed = [s for s in sqlglot.parse(_raw_body(stmt),
                                           read=spec.sqlglot_dialect)
                  if s is not None]
    except Exception:
        # sqlglot 30.14 raises for `WITH RESULT SETS` and for EXECUTE AS.
        return [_EXEC_UNREADABLE_MSG], "ddl"

    node = parsed[0] if len(parsed) == 1 else None
    # ExecuteSql is checked first: it is the sp_executesql form of a call.
    if (node is None or isinstance(node, exp.ExecuteSql)
            or not isinstance(node, exp.Execute)
            or not isinstance(node.this, exp.Table)):
        return [_EXEC_DYNAMIC_MSG], "ddl"

    parts = [p.name for p in node.this.parts]
    if not parts or not parts[-1] or parts[-1].startswith("@"):
        return [_EXEC_DYNAMIC_MSG], "ddl"     # a procedure name in a variable
    tokens = _exec_tokens(_raw_body(stmt), spec.sqlglot_dialect)
    # A 3-part name reaches another database on the same server, as USE
    # does (operator, 2026-12-20). A linked server stays refused.
    if len(parts) >= 4:
        return [_EXEC_OTHER_DB_MSG], "ddl"
    if _exec_has_empty_part(tokens):
        return [_EXEC_EMPTY_PART_MSG], "ddl"

    name = parts[-1].lower()
    if name == "sp_configure":
        option = _SP_CONFIGURE_OPTION_RE.search(_raw_body(stmt))
        if option and " ".join(option.group(1).lower().split()) in _SP_CONFIGURE_REFUSED:
            return [_SP_CONFIGURE_REFUSED_MSG.format(option=option.group(1))], "ddl"
        return [], "ddl"
    if (name in spec.blocked_functions
            or name in _ast_module()._config_blocked(engine)):
        return [f"`{name}` is not allowed. It reaches the server outside SQL."], "ddl"

    if _exec_has_at(tokens):
        return [_EXEC_AT_MSG], "ddl"

    if name.startswith(_MSSQL_SYSTEM_PREFIXES):
        if name in _MSSQL_REFUSED_SYSTEM_PROCS:
            return [_EXEC_SYSTEM_MSG.format(name=name)], "ddl"
        if name in MSSQL_READ_ONLY_PROCS and (
                len(parts) == 1 or parts[0].lower() == "sys"):
            return [], "ro"
    return [], "ddl"


# Default SET allowlist if bot_config.set_allowed_params is missing.
# Production list lives in DB; this is just a safety floor.
SET_ALLOWED_DEFAULT: frozenset[str] = frozenset({
    "work_mem", "statement_timeout", "lock_timeout",
    "idle_in_transaction_session_timeout",
    "enable_seqscan", "enable_indexscan", "enable_bitmapscan",
    "enable_hashjoin", "enable_mergejoin", "enable_nestloop",
    "enable_indexonlyscan",
    "random_page_cost", "seq_page_cost", "cpu_tuple_cost",
    "cpu_index_tuple_cost", "cpu_operator_cost", "effective_cache_size",
    "default_statistics_target",
    "geqo", "geqo_threshold",
    "from_collapse_limit", "join_collapse_limit", "jit",
})


def _load_set_allowed() -> set[str]:
    """Load the SET parameter allowlist from bot_config. Falls back to
    SET_ALLOWED_DEFAULT if the row is missing or any error occurs (e.g.
    bot DB unreachable at safety-check time — fail-closed-ish)."""
    try:
        from . import config as cfg
        v = cfg.get_setting("set_allowed_params", "")
    except Exception:
        return set(SET_ALLOWED_DEFAULT)
    if not v or not v.strip():
        return set(SET_ALLOWED_DEFAULT)
    return {p.strip().lower() for p in v.split(",") if p.strip()}


def set_allowed() -> set[str]:
    """The parameters that everybody may SET, in lower case."""
    return _load_set_allowed()


def _explain_analyze_allowed() -> bool:
    """bot_config.allow_explain_analyze gate (default off). Fail-closed on
    any error so a DB blip never opens the EXPLAIN ANALYZE path."""
    try:
        from . import config as cfg
        v = cfg.get_setting("allow_explain_analyze", "off")
    except Exception:
        return False
    return (v or "").strip().lower() in {"on", "true", "yes", "1"}


def _selects_into(stripped: str) -> bool:
    """True for `SELECT ... INTO <table> ...`, which creates a relation.

    Postgres and T-SQL both spell "create a table from this result" this way, and
    it leads with SELECT, so every leading-word rule reads it as a read. The
    detector is deliberately blunt — a top-level INTO anywhere in a SELECT — for
    two reasons: the classification only ever moves UPWARD (a false positive asks
    for a DDL approval on a read, which is annoying and safe, while a false
    negative hands a table-creating write the read-only credential), and the
    parenthesis-depth walk below is enough to keep a subquery's own INTO from
    counting.

    `stripped` has string literals removed by the caller, so an INTO inside a
    literal cannot reach here.
    """
    depth = 0
    for m in re.finditer(r"[()]|\bINTO\b", stripped, flags=re.IGNORECASE):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            return True
    return False


# A PostgreSQL row-lock clause: FOR UPDATE, FOR NO KEY UPDATE, FOR SHARE or
# FOR KEY SHARE. Each one needs the UPDATE privilege on the locked table.
_ROW_LOCK_RE = re.compile(
    r"\bFOR\s+(?:NO\s+KEY\s+UPDATE|UPDATE|KEY\s+SHARE|SHARE)\b",
    re.IGNORECASE)


def _locks_rows(stripped: str) -> bool:
    """True when the statement has a row-lock clause, at any depth.

    `stripped` has string literals removed by the caller. Quoted identifiers
    are removed here, so a column named "for update" does not count. A false
    positive only asks for a write approval on a read, which is safe.
    """
    return _ROW_LOCK_RE.search(
        re.sub(r'"(?:[^"]|"")*"', '""', stripped)) is not None


def _explain_analyzes(stripped: str) -> bool:
    """True when this EXPLAIN executes the statement it wraps.

    Two forms run it: the legacy `EXPLAIN ANALYZE [VERBOSE] stmt` and the
    option list `EXPLAIN (ANALYZE [TRUE | ON | 1], ...) stmt`. `ANALYZE FALSE`,
    `OFF` or `0` only plans. Request 22808 (2026-12-21) was `EXPLAIN (ANALYZE
    FALSE, ...)` and was refused as if it ran the write it wrapped.

    Any value this does not know counts as true. `stripped` has string
    literals removed by the caller, so `ANALYZE 'false'` also counts as true.
    A wrong True only refuses a plan, which is safe.
    """
    # `\s*`, not `\s+`: PostgreSQL also reads `EXPLAIN(ANALYZE) ...`.
    m = re.match(r"^\s*EXPLAIN\b\s*", stripped, flags=re.IGNORECASE)
    if not m:
        return False
    rest = stripped[m.end():]
    if not rest.startswith("("):
        # PostgreSQL accepts only ANALYZE before VERBOSE. The other order is a
        # syntax error, so counting it too costs nothing.
        return re.match(r"(?:VERBOSE\s+)?ANALY[SZ]E\b", rest,
                        flags=re.IGNORECASE) is not None
    close = rest.find(")")
    options = rest[1:close] if close != -1 else rest[1:]
    for option in options.split(","):
        words = option.split()
        if words and words[0].upper() in ("ANALYZE", "ANALYSE"):
            value = words[1].upper() if len(words) > 1 else "TRUE"
            if value not in ("FALSE", "OFF", "0"):
                return True
    return False


def _explain_inner(stripped: str) -> str | None:
    """The SQL wrapped by EXPLAIN [(...)] [ANALYZE ...], or None if it can't
    be isolated. Handles both the option-list form
    `EXPLAIN (ANALYZE, BUFFERS) ...` and the legacy bare
    `EXPLAIN ANALYZE [VERBOSE] ...`."""
    m = re.match(r"^\s*EXPLAIN\b\s*", stripped, flags=re.IGNORECASE)
    if not m:
        return None
    rest = stripped[m.end():].lstrip()
    if rest.startswith("("):                       # EXPLAIN (ANALYZE, ...) stmt
        rest = re.sub(r"^\([^)]*\)\s*", "", rest)
    else:                                          # EXPLAIN ANALYZE [VERBOSE] stmt
        rest = re.sub(r"^(?:(?:ANALY[SZ]E|VERBOSE)\s+)+", "", rest,
                      flags=re.IGNORECASE)
    rest = rest.lstrip()
    return rest or None


def _explain_wraps_read(stripped: str) -> bool:
    """True iff the statement wrapped by EXPLAIN [ANALYZE] is a pure read
    (SELECT / WITH-read / VALUES / TABLE). A WITH must not embed
    INSERT/UPDATE/DELETE/MERGE (same rule as the top-level CTE-DML ban).
    Gate for EXPLAIN ANALYZE, whose ANALYZE actually executes the wrapped
    statement — a write must never slip through."""
    inner = _explain_inner(stripped)
    if not inner:
        return False
    head = inner.split(None, 1)
    kw = head[0].upper().strip("(")
    if kw in {"SELECT", "VALUES", "TABLE"}:
        return True
    if kw == "WITH":
        return not any(_contains_keyword(inner, k)
                       for k in ("INSERT", "UPDATE", "DELETE", "MERGE"))
    return False


@dataclass
class StatementInfo:
    """Classified per-statement info. `rewritten` is what the bot will
    actually execute (e.g. `SET` rewritten to `SET LOCAL`)."""
    raw: str
    rewritten: str
    kind: str  # "set" | "ro" | "rw" | "ddl"
    leading: str  # uppercase leading word (e.g. SELECT, SET, UPDATE)


@dataclass
class SafetyReport:
    is_destructive: bool = False
    keywords_found: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    statements: list[StatementInfo] = field(default_factory=list)
    main_tier: str = "ro"   # tier shared by all non-SET statements
    rewritten_sql: str = ""  # SET-rewritten + ;-joined; for legacy callers
    # Reasons the caller must acknowledge before this runs. Only ever populated
    # in `unrestricted` mode: for everyone else the same conditions are
    # blockers, and a blocker is not something you can click past.
    confirmations: list[str] = field(default_factory=list)
    # A super-admin's script in BEGIN ... COMMIT ("commit") or BEGIN ...
    # ROLLBACK ("rollback"), on an engine with transactions. The wrapper is not in `statements`:
    # the executor runs the inner statements in one transaction and ends it
    # this way. Empty when the request has no wrapper.
    txn_wrapper: str = ""
    # A super-admin's PostgreSQL script with BEGIN, COMMIT or ROLLBACK in the
    # middle: (position, text) pairs. The statement runs before the main
    # statement at that position (0-based), or after the last one when the
    # position equals the count. The control statements are not in
    # `statements`. The executor runs the script in autocommit, so each
    # BEGIN ... COMMIT block commits on its own. Empty for other requests.
    txn_segments: list = field(default_factory=list)
    # A super-admin's SQL Server script, as batches (see MssqlBatch). Empty
    # when each statement runs as a batch of its own.
    mssql_batches: list = field(default_factory=list)
    # A super-admin's SQL Server script with RECONFIGURE, CREATE DATABASE or
    # another statement that cannot run in a transaction: it runs in autocommit.
    mssql_autocommit: bool = False

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def needs_confirmation(self) -> bool:
        """True when nothing blocks this, but it deletes or rewrites in bulk.

        Separate from `blocked` on purpose: a blocker means "no", this means
        "yes, once you have said so out loud". A caller that ignores it runs
        the statement — the flag is the whole enforcement, so it belongs in the
        submit path, not in the UI alone.
        """
        return bool(self.confirmations) and not self.blockers


# A long value list that does not fit in one statement, written as ONE token:
# sqlparse reads a string literal as a single token however long it is. Only for
# engines where the rewrite is plain SQL the user can type.
_ONE_VALUE_LIST = {
    "postgres": "You can also pass the list as one array value: "
                "`WHERE id = ANY('{1,2,3}'::bigint[])`.",
    "mssql": "You can also pass the list as one string: "
             "`WHERE id IN (SELECT value FROM STRING_SPLIT('1,2,3', ','))`.",
}


def _too_big_to_check(detail: str, engine: str) -> str:
    """The refusal for a statement sqlparse will not group.

    `detail` is the SQLParseError text: "Maximum number of tokens exceeded" for
    the token cap, "Maximum grouping depth exceeded" or "Maximum recursion depth
    exceeded" for nesting. The numbers were measured on sqlparse 0.5.5: an
    `IN (...)` list written `1, 2, 3` reaches the token cap at about 3,300
    values, and a chain of `+` or `||` reaches the depth cap before 300 terms.
    """
    if "number of tokens" in detail:
        tip = _ONE_VALUE_LIST.get(engine)
        return ("This statement is too long to check. A statement can have at "
                "most 10,000 SQL tokens, about 3,000 values in an `IN (...)` "
                "list. Split it into several statements in the same script."
                + (f" {tip}" if tip else ""))
    return ("This statement is nested too deeply to check. It has more than 100 "
            "levels of brackets, or a chain of more than 100 operators such as "
            "`+`, `||` or `=`. Split it into smaller statements. To build a "
            "long string, use `concat(a, b, c)` in place of `a || b || c`.")


def analyze(sql: str, engine: str = "postgres",
            unrestricted: bool = False, session: bool = False) -> SafetyReport:
    """Classify `sql` and decide what stops it.

    `unrestricted` is the SUPER-ADMIN path and it is a boolean, not a principal:
    this module stays pure and the caller does the identity work
    (`admins.is_super_admin`). With it set, the bulk-destructive refusals become
    `confirmations` instead of `blockers` — see IRREVERSIBLE_LEADING for what
    still asks, and `_silences_audit` for the one thing that still refuses.

    Default is False, so every existing caller keeps byte-identical behaviour.

    `session`: a super-admin's PostgreSQL request that runs in the session of
    its web editor tab (tab_session.py). Then a request of SET statements only
    is allowed (the values stay for the next run), and a cursor WITH HOLD or a
    prepared statement can be used alone. Read only with `unrestricted`.
    """
    report = SafetyReport()
    session = bool(session and unrestricted)
    # Runs before any parsing: sqlparse models ALTER SYSTEM as a generic
    # Command, so the text scan is the only thing that can see it, and this must
    # not be reachable past an early return further down.
    silenced = _silences_audit(sql)
    if silenced:
        report.blockers.append(
            f"Changing the `{silenced}` logging setting is blocked for every "
            f"user, super-admins included. The audit trail is the reason to run "
            f"SQL through QueryHub. A statement that stops logging would make "
            f"that trail optional. If you intend this change, make it outside "
            f"QueryHub.")
        return report
    # Also before any parsing, and for everyone. Each check below reads the
    # text as sqlparse does. With a nested block comment the server reads
    # other text, so no verdict from here on would be about the SQL that runs.
    if has_nested_block_comment(sql):
        report.blockers.append(_NESTED_COMMENT_REFUSAL)
        return report
    spec = engines.spec(engine)
    # Before any parsing, and for everyone: no check below reads the name
    # that PostgreSQL reads.
    if spec.name == "postgres" and has_unicode_escape_identifier(sql):
        report.blockers.append(_UNICODE_NAME_REFUSAL)
        return report
    mssql_wrapper = ""
    if unrestricted and spec.name == "mssql":
        sql, mssql_wrapper, wrap_err = _mssql_unwrap_txn_text(sql)
        if wrap_err:
            report.blockers.append(wrap_err)
            return report
        # GO batches and control-flow blocks. The checks below read the flat
        # parts. The executor sends the batches as written.
        mssql_plan, mssql_parts, plan_err = _mssql_plan(sql)
        if plan_err:
            report.blockers.append(plan_err)
            return report
        if mssql_parts:
            sql = "\n;\n".join(mssql_parts)
        if any(b.one or b.repeat > 1 for b in mssql_plan):
            report.mssql_batches = mssql_plan
    if spec.name == "clickhouse":
        ch_blocker = _clickhouse_blocker(sql)
        if ch_blocker:
            report.blockers.append(ch_blocker)
            return report
    # Per-engine classification. Each spec field that is None falls back to
    # the Postgres module constant below, so the postgres path is
    # byte-identical to the pre-engine code. A non-Postgres three-tier
    # engine (MSSQL) supplies its own T-SQL keyword sets.
    spec = engines.spec(engine)
    read_only = spec.read_only
    allowed_leading = spec.allowed_leading or ALLOWED_LEADING
    banned_leading = spec.banned_leading or BANNED_LEADING_REASONS
    rw_keywords = spec.rw_keywords or RW_KEYWORDS
    ddl_keywords = spec.ddl_keywords or DDL_KEYWORDS
    destructive = spec.destructive_keywords or DESTRUCTIVE_KEYWORDS
    try:
        parsed = sqlparse.parse(sql)
    except SQLParseError as exc:
        # sqlparse bounds its own running time: it refuses a statement of more
        # than 10,000 tokens, or one nested more than 100 levels deep. Nothing
        # below can classify what was not parsed, so the statement is refused
        # for everyone, super-admins included. Before this the error escaped as
        # a 500 from submit and from the editor's classify call.
        report.blockers.append(_too_big_to_check(str(exc), engine))
        return report
    statements = [s for s in parsed if _has_real_tokens(s)]
    if not statements:
        report.blockers.append("Query is empty.")
        return report

    # Parser-differential gate. Everything below classifies what SQLPARSE
    # sees, but the SERVER is what runs the text — and the two tokenizers
    # disagree about backslashes inside string literals. sqlparse accepts
    # `\'` as an escaped quote (MySQL convention); PostgreSQL with
    # standard_conforming_strings=on (default since 9.1) and T-SQL both read
    # `'\'` as a COMPLETE one-character string. So
    #     UPDATE t SET a = '\'; DELETE FROM t; --' WHERE id = 5
    # is ONE statement to sqlparse (with a WHERE that reassures every guard
    # below) and THREE to the server: an unfiltered UPDATE plus a hidden
    # DELETE. That breaks the product's central invariant — the approved text
    # must be the executed text — and silently falsifies the audited
    # statement count. Cross-check the decomposition against the engine's own
    # parser and fail CLOSED on any disagreement. Deliberately independent of
    # bot_config.ast_safety_enabled: this protects the core guarantee, so it
    # is not an operator-flippable second opinion.
    # A backslash before a quote inside a normal literal makes the two parsers
    # read different SQL even when they agree on the statement COUNT, so this
    # runs before the count gate rather than inside it.
    bad_literal = _backslash_escape_in_literal(sql)
    if bad_literal is not None:
        # E'...' is a PostgreSQL extension; suggesting it on SQL Server would
        # send the user to a syntax error.
        escape_hint = ("Escape a quote as '', or use an E'...' literal. Then "
                       "the reviewed SQL is exactly the SQL that runs."
                       if spec.name == "postgres" else
                       "Escape a quote as ''. Then the reviewed SQL is exactly "
                       "the SQL that runs.")
        report.blockers.append(
            "Statement structure is ambiguous: QueryHub's parser and this "
            "engine would read this SQL differently. The cause is a backslash "
            f"before a quote inside the literal {bad_literal[:40]!r}. On this "
            "server, a backslash in a literal is an ordinary character. So the "
            "quote after the backslash closes the string. The text after that "
            "quote can become a comment, including a WHERE clause. "
            + escape_hint)
        return report

    bad_name = _backslash_before_quote_in_name(sql)
    if bad_name is not None:
        report.blockers.append(
            "Statement structure is ambiguous: QueryHub's parser and this "
            "engine would read this SQL differently. The cause is a backslash "
            f"before a quote inside the quoted name {bad_name[:40]!r}. On this "
            "server, a backslash in a name is an ordinary character. So the "
            "quote after the backslash ends the name. The text after that "
            "quote can become a comment, including a WHERE clause. Use a name "
            "with no backslash before its closing quote.")
        return report

    if _statement_count_disagrees(sql, spec):
        report.blockers.append(
            "Statement structure is ambiguous: QueryHub's parser and this "
            "engine would read this SQL differently. The usual cause is a "
            "backslash inside a string literal. Rewrite the literal without "
            "backslash escapes, or split the statements explicitly. Then the "
            "reviewed SQL is exactly the SQL that runs.")
        return report

    # set_config() is SET by another name. The SET branch below only runs when
    # the LEADING word is SET, so `SELECT set_config('statement_timeout','0',
    # false)` used to sail past the whole allow-list + value policy: it could
    # re-enable an unlimited statement_timeout, undo the CVE-2018-1058
    # search_path pin, or — via `set_config('role', <other team's role>)` —
    # step out of the per-team SET LOCAL ROLE fence. Route the function form
    # through exactly the same policy as the statement form. Independent of
    # ast_safety_enabled for the same reason as the gate above.
    set_allowed = _load_set_allowed()
    set_config_blockers = _check_set_config_calls(sql, spec, set_allowed=set_allowed)
    if set_config_blockers:
        report.blockers.extend(set_config_blockers)
        return report

    seg_controls: dict[int, str] = {}
    if unrestricted:
        seg_err = ""
        if spec.name == "postgres" and not mssql_wrapper:
            seg_controls, seg_err = _pg_txn_segments(statements)
        if seg_err:
            report.blockers.append(seg_err)
            return report
        if mssql_wrapper:
            wrapper, wrap_err = mssql_wrapper, ""
        elif seg_controls:
            wrapper, wrap_err = "", ""
        else:
            statements, wrapper, wrap_err = _unwrap_txn(statements, spec.name)
        if wrap_err:
            report.blockers.append(wrap_err)
            return report
        if wrapper and spec.name not in _TXN_ENGINES:
            if wrapper == "rollback":
                report.blockers.append(_TXN_WRAP_NO_ROLLBACK_MSG)
                return report
            # No transaction to keep: the statements run as without BEGIN.
            report.confirmations.append(_TXN_WRAP_NO_TXN_COST)
        elif wrapper:
            if spec.name == "postgres" and any(
                    is_txn_incompatible(s.value) for s in statements):
                report.blockers.append(_TXN_WRAP_INCOMPATIBLE_MSG)
                return report
            report.txn_wrapper = wrapper
            if wrapper == "rollback":
                report.warnings.append(_TXN_WRAP_ROLLBACK_NOTE)

    seen_main = False
    main_tier_set: set[str] = set()

    for stmt in statements:
        leading = _first_word_from_statement(stmt)
        if leading is None:
            continue  # only-whitespace/comment chunk
        upper = leading.upper()
        if id(stmt) in seg_controls:
            # Runs in its place among the main statements (txn_segments). A
            # SET after it is refused below, as after any main statement.
            seen_main = True
            report.txn_segments.append((
                sum(1 for st in report.statements if st.kind != "set"),
                stmt.value.strip().rstrip(";").strip()))
            continue
        # A super-admin's T-SQL SET: a variable assignment (SET @x = ...) or
        # a session option (SET NOCOUNT ON). It is a statement of the script.
        ts_set = unrestricted and spec.name == "mssql" and upper == "SET"
        ts_var_set = ts_set and re.match(r"^\s*SET\s+@", code_text(stmt.value)) is not None
        if ts_set and re.match(r"^\s*SET\s+IMPLICIT_TRANSACTIONS\b",
                               code_text(stmt.value), re.IGNORECASE):
            report.blockers.append(_MSSQL_IMPLICIT_TXN_MSG)
            return report

        # --- SET branch ---
        if upper == "SET" and not ts_set:
            if not spec.set_local_supported:
                report.blockers.append(
                    _CH_SUPER_MSG["SET"]
                    if unrestricted and spec.name == "clickhouse"
                    else "SET statements are not supported on this engine."
                )
                return report
            if seen_main:
                report.blockers.append(
                    "SET statements must come BEFORE the main query. "
                    "Move all SET LOCAL ... lines to the top of your "
                    "submission."
                )
                return report
            ok, rewritten, err = _validate_set(stmt.value, set_allowed,
                                               unrestricted=unrestricted)
            if not ok:
                report.blockers.append(err)
                return report
            if rewritten.upper().startswith("SET LOCAL ROLE "):
                # The role change needs the elevated role, which only the ddl
                # tier enters. The script then runs at that tier.
                main_tier_set.add("ddl")
            report.statements.append(StatementInfo(
                raw=stmt.value.strip().rstrip(";").strip(),
                rewritten=rewritten,
                kind="set",
                leading="SET",
            ))
            continue

        # --- non-SET (main) branch ---
        seen_main = True

        # Read-only engine (e.g. ClickHouse): permit only read statements,
        # rejected BEFORE tier classification — the load-bearing guard that
        # keeps a read-only target read-only even if a write keyword slips
        # past the per-engine allow-list.
        # A super-admin on an engine with `super_admin_writes` passes for the
        # words in `super_admin_leading`, which are classified ddl below.
        super_write = (unrestricted and spec.super_admin_writes
                       and upper in spec.super_admin_leading)
        if (read_only and unrestricted and spec.super_admin_writes
                and upper in _CH_SUPER_MSG):
            report.blockers.append(_CH_SUPER_MSG[upper])
            return report
        if read_only and upper not in _READ_ONLY_LEADING and not super_write:
            report.blockers.append(
                f"This target's engine is read-only. It accepts only SELECT "
                f"and WITH queries, and this statement starts with `{leading}`."
            )
            return report

        # A super-admin's KILL on SQL Server. Everyone else gets the banned
        # reason below. A super-admin gets one exact form, alone in the request.
        kill_spid: int | None = None
        if unrestricted and spec.name == "mssql" and upper == "KILL":
            kill_spid = mssql_kill_spid(stmt.value)
            if kill_spid is None:
                report.blockers.append(_KILL_FORM_MSG)
                return report
            if sum(1 for s in statements
                   if _first_word_from_statement(s) is not None) != 1:
                report.blockers.append(_KILL_ALONE_MSG)
                return report
            report.confirmations.append(_kill_cost(kill_spid))

        super_leading = spec.super_admin_leading
        # A super-admin's ROLLBACK TO SAVEPOINT. Any other ROLLBACK stays
        # refused here: it would end QueryHub's transaction.
        rollback_to = (unrestricted and spec.name == "postgres"
                       and upper == "ROLLBACK"
                       and _PG_ROLLBACK_TO_RE.match(_txn_control_text(stmt))
                       is not None)
        # SQL Server: ROLLBACK TRAN <name> back to a savepoint that the same
        # script saved. QueryHub's own transaction has no name, so the server
        # refuses any other name.
        if (unrestricted and spec.name == "mssql" and upper == "ROLLBACK"):
            m = _MSSQL_ROLLBACK_TRAN_RE.match(_txn_control_text(stmt))
            rollback_to = m is not None and m.group("name") in {
                sm.group("name") for sm in (
                    _MSSQL_SAVE_TRAN_RE.match(code_text(st.value))
                    for st in statements) if sm}
        # A session option runs at the top tier: SET IDENTITY_INSERT needs
        # ALTER on the table. A variable assignment keeps the tier of a read.
        super_word = unrestricted and (upper in super_leading or rollback_to
                                       or (ts_set and not ts_var_set))
        if (upper in banned_leading and kill_spid is None
                and not super_word):
            report.blockers.append(banned_leading[upper])
            return report

        # A super-admin's LOCK. Alone in a request it runs in autocommit, and
        # PostgreSQL refuses LOCK outside a transaction block.
        if (unrestricted and spec.name == "postgres" and upper == "LOCK"
                and sum(1 for s in statements
                        if (_first_word_from_statement(s) or "SET").upper()
                        != "SET") == 1):
            report.blockers.append(_LOCK_ALONE_MSG)
            return report

        if (upper not in allowed_leading and kill_spid is None
                and not super_word and not ts_set):
            report.blockers.append(
                f"Unrecognized SQL: the leading word '{leading}' is not allowed. "
                f"Check for a mistyped keyword, such as UPDATE, DELETE or SELECT."
            )
            return report

        # A super-admin's stored-procedure call on SQL Server. The gates above
        # let it through for a super-admin only. These checks refuse the forms
        # that run text nobody reviewed or that leave the target database.
        exec_tier: str | None = None
        if (unrestricted and spec.name == "mssql"
                and upper in _MSSQL_EXEC_LEADING):
            exec_blockers, exec_tier = _mssql_exec_blockers(stmt, spec, engine)
            if exec_blockers:
                report.blockers.extend(exec_blockers)
                return report

        # CTE-DML ban.
        if upper == "WITH":
            stripped = _stripped_body(stmt)
            for kw in ("INSERT", "UPDATE", "DELETE", "MERGE"):
                if _contains_keyword(stripped, kw):
                    report.blockers.append(
                        f"CTE-embedded {kw} is not allowed inside WITH. "
                        f"Submit the {kw} as its own statement so the admin "
                        f"reviews it at the correct permission tier."
                    )
                    return report

        # EXPLAIN ANALYZE EXECUTES the wrapped statement. It is allowed only
        # when bot_config.allow_explain_analyze is on AND the wrapped statement
        # is a pure read (SELECT / WITH-read / VALUES / TABLE). EXPLAIN ANALYZE
        # of a write or DDL would actually run it, so that stays blocked
        # regardless of the toggle. Plain EXPLAIN (no ANALYZE) never executes
        # and is always fine.
        if upper == "EXPLAIN":
            stripped = _stripped_body(stmt)
            # ANALY[SZ]E, not ANALYZE: PostgreSQL accepts the British spelling
            # as an exact synonym, and matching only the American one let
            # `EXPLAIN ANALYSE` past this gate entirely — including
            # `EXPLAIN ANALYSE UPDATE ...`, which really performs the write that
            # the comment above promises stays blocked regardless of the toggle.
            # Measured with the toggle off, 2026-07-30: ANALYZE blocked, ANALYSE
            # not, for SELECT, UPDATE and pg_read_file alike.
            #
            # `_explain_analyzes` reads the option list, so `ANALYZE FALSE`
            # counts as the plain EXPLAIN that it is (request 22808).
            if _explain_analyzes(stripped):
                if not _explain_analyze_allowed():
                    report.blockers.append(
                        "EXPLAIN ANALYZE is not allowed here (it executes the "
                        "wrapped statement). Use plain EXPLAIN."
                    )
                    return report
                if not _explain_wraps_read(stripped):
                    report.blockers.append(
                        "EXPLAIN ANALYZE is allowed only for read queries "
                        "(SELECT or WITH). Here it would run a write or DDL "
                        "statement. Submit that statement as a normal request."
                    )
                    return report
                # ANALYZE executes the inner query. sqlglot parses the whole
                # EXPLAIN as an opaque Command, so the module-level AST check
                # below can't see inside it — scan the inner statement here so
                # file / cross-DB / exec functions (pg_read_file, dblink, ...)
                # can't ride in via EXPLAIN ANALYZE. Use the raw (literals
                # intact) body: the literal-stripped `stripped` doesn't parse
                # once casts / IN-lists lose their operands.
                from . import ast_safety as _ast
                _inner = _explain_inner(_raw_body(stmt))
                _inner_blockers = _ast.check(
                    _inner, engine=engine, sql_text=unrestricted) if _inner else [
                    "QueryHub could not parse the statement inside EXPLAIN "
                    "ANALYZE."]
                if _inner_blockers:
                    report.blockers.extend(_inner_blockers)
                    return report
                # Allowed read-only EXPLAIN ANALYZE — falls through and is
                # classified 'ro' below (runs with RO credentials).
            else:
                # PLAIN EXPLAIN, same blind spot for the same reason: sqlglot
                # parses `EXPLAIN ...` as an opaque Command, so the module-level
                # AST check below never sees the wrapped statement, and
                # `EXPLAIN SELECT pg_read_file('/etc/passwd')` passed every gate
                # while the bare call was blocked.
                #
                # Plain EXPLAIN plans without executing, so a VOLATILE function is
                # not called and nothing is read. That is an argument about
                # volatility, not about this code: an IMMUTABLE function with
                # constant arguments IS folded at plan time, and the blocklist is
                # not curated by volatility. Scanning here costs one parse and
                # removes the dependency on that reasoning — and makes the two
                # EXPLAIN forms answer the same way, which is what anyone reading
                # this file will assume.
                from . import ast_safety as _ast
                _inner = _explain_inner(_raw_body(stmt))
                if _inner:
                    _inner_blockers = _ast.check(_inner, engine=engine, sql_text=unrestricted)
                    if _inner_blockers:
                        report.blockers.extend(_inner_blockers)
                        return report

        # Destructive flag.
        if upper in destructive:
            report.is_destructive = True
            if upper not in report.keywords_found:
                report.keywords_found.append(upper)

        # Bulk-destructive: refuse, or ask first in unrestricted mode.
        #
        # `_stop_or_confirm` is what keeps the two modes from drifting: one
        # condition, evaluated once, routed to blockers or confirmations by one
        # flag. Returning True means the caller must stop reading this statement
        # (a blocker is final); False means carry on and let the confirmation
        # ride along.
        #
        # Two messages rather than one, because a refusal and a question do not
        # read the same — and because the refusal wording is asserted by tests
        # that predate this mode, so it has to stay exactly as it was.
        def _stop_or_confirm(blocked_msg: str, confirm_msg: str) -> bool:
            if unrestricted:
                report.confirmations.append(confirm_msg)
                return False
            report.blockers.append(blocked_msg)
            return True

        if unrestricted:
            body = _raw_body(stmt)
            if upper in IRREVERSIBLE_LEADING:
                report.confirmations.append(
                    f"{upper} cannot be undone. When this runs, the objects and "
                    f"every row in them are gone.")
            elif _ALTER_DROPS_RE.search(body):
                what = _ALTER_DROPS_RE.search(body).group(1).upper()
                report.confirmations.append(
                    f"This drops a {what.lower()}. Dropping a column also "
                    f"deletes its data.")

        # MERGE is a write whose row selector is the ON condition, not a WHERE
        # clause, so it slipped past both write guards below: `MERGE INTO t
        # USING s ON true WHEN MATCHED THEN UPDATE SET ...` touches every
        # matched row, exactly what "UPDATE with always-true WHERE" blocks.
        # Check the ON condition with the same tautology rule.
        if upper == "MERGE":
            on_text = _extract_merge_on_text(sql, spec)
            if on_text is None:
                if _stop_or_confirm(
                        "MERGE without an ON condition is blocked. The ON "
                        "condition limits the rows that a MERGE changes.",
                        "This MERGE has no ON condition, so it can touch every "
                        "row it matches."):
                    return report
            elif _where_is_always_true(on_text):
                if _stop_or_confirm(
                        "MERGE with an always-true ON condition is blocked, "
                        "for example `ON TRUE` or `ON 1=1`. The ON condition "
                        "must limit the rows that the MERGE changes.",
                        "This MERGE's ON condition is always true, so it "
                        "touches every row."):
                    return report

        # WHERE-required check (UPDATE, DELETE).
        if upper in WHERE_REQUIRED_KEYWORDS:
            where_text = _extract_where_text(stmt)
            if where_text is None:
                if _stop_or_confirm(
                        f"{upper} without a WHERE clause is blocked. Add a "
                        f"WHERE clause that selects specific rows.",
                        f"This {upper} has no WHERE clause, so it rewrites "
                        f"every row in the table."):
                    return report
            elif _where_is_always_true(where_text):
                if _stop_or_confirm(
                        f"{upper} with an always-true WHERE clause is blocked, "
                        f"for example `WHERE 1=1`, `WHERE TRUE` or `OR 1=1`. "
                        f"The WHERE clause must limit the rows that the "
                        f"{upper} changes.",
                        f"This {upper}'s WHERE clause is always true, so it "
                        f"rewrites every row in the table."):
                    return report

        # Classify tier.
        #
        # `SELECT ... INTO new_table ...` is checked FIRST, before the leading
        # word decides anything: it leads with SELECT and it CREATES A TABLE.
        # Postgres treats it as CREATE TABLE AS, T-SQL the same — so it was
        # classified `ro`, reviewed as a read, and handed the read-only
        # credential. The credential would refuse it, which is the backstop, but
        # the approver was shown the wrong thing and `CREATE TABLE AS`, the exact
        # same operation written differently, has always been ddl. Same operation,
        # same tier.
        #
        # Ending or cancelling a server session (pg_terminate_backend,
        # pg_cancel_backend) comes before all of that. ast_safety refuses it for
        # everyone else. For a super-admin it asks first and runs at the top
        # tier. A login can signal a session only with the privileges of the
        # login of that session, or with pg_signal_backend. The elevated role
        # that the ddl tier assumes can. EXPLAIN keeps its own strict inner
        # check.
        ends = (sorted(_ast_module().session_control_calls(stmt.value, engine))
                if unrestricted and spec.name == "postgres" and upper != "EXPLAIN"
                else [])
        if ends:
            report.confirmations.append(_session_control_cost(ends))
            tier = "ddl"
        elif kill_spid is not None:
            # The SQL Server form of the same thing. The ddl login cannot KILL
            # (error 6102). The executor enters the super-admin login first
            # (EXECUTE AS LOGIN, see executor._run_mssql), which can.
            tier = "ddl"
        elif super_word:
            # Only reachable in unrestricted mode (the gate above refuses it
            # for everyone else). The body of a DO block or a procedure is
            # OPAQUE to every guard in this module — no keyword scan, no AST
            # pass, no WHERE-clause check reaches inside it — so it is
            # classified at the HIGHEST tier rather than by what it appears to
            # do. Anything else would be a hole with a polite name: the block
            # in the report that prompted this classified as `ro` and would
            # have been handed the read-only credential while its body created
            # a LOGIN role. Top tier means the ddl credential, the elevated
            # role, and the ddl-tier grant check — which is the honest price
            # for running something nothing can inspect.
            #
            # A SQL Server EXEC is opaque for the same reason: the procedure
            # body is not in the statement. The one exception is the short list
            # of system procedures that only read the catalog
            # (MSSQL_READ_ONLY_PROCS), which `_mssql_exec_blockers` puts at
            # `ro`. The read-only login holds DENY EXECUTE, so the database
            # still refuses a user procedure that reaches that login.
            tier = exec_tier or "ddl"
        elif upper == "SELECT" and _selects_into(_stripped_body(stmt)):
            tier = "ddl"
        elif upper in ddl_keywords:
            tier = "ddl"
        elif upper in rw_keywords:
            tier = "rw"
        elif upper == "WITH":
            stripped = _stripped_body(stmt)
            if any(_contains_keyword(stripped, k) for k in ddl_keywords):
                tier = "ddl"
            elif any(_contains_keyword(stripped, k) for k in rw_keywords):
                tier = "rw"
            else:
                tier = "ro"
        else:
            tier = "ro"

        # A SELECT that calls `setval` or `nextval` changes a sequence. It leads
        # with SELECT, so the leading word said `ro`, the approver saw a read,
        # and the read-only login ran it. Requests 11826 and 11827 (2026-10-19)
        # were `SELECT setval(...)` from a super-admin: classified `ro`, run with
        # the read-only login, and refused by the server with "Permission denied
        # for sequence". Where a read-only login does hold sequence privileges,
        # the same statement would have used up values with no write review.
        # Same operation, same tier: it is a write. EXPLAIN plans without running
        # the call, so it keeps its own tier.
        if (tier == "ro" and spec.name == "postgres" and upper != "EXPLAIN"
                and _ast_module().sequence_write_calls(stmt.value, engine)):
            tier = "rw"

        # A SELECT with a row-lock clause (FOR UPDATE, FOR NO KEY UPDATE, FOR
        # SHARE, FOR KEY SHARE) is a write. PostgreSQL asks for the UPDATE
        # privilege on each locked table, and pg_read_all_data does not give it.
        # It also refuses the lock in a read-only transaction. Request 22496
        # (2026-12-21) was `EXPLAIN SELECT ... FOR UPDATE OF t, m SKIP LOCKED`:
        # classified `ro`, run with the read-only login, and refused with
        # "permission denied for table". Plain EXPLAIN counts too: the server
        # checks the privilege when it plans the statement.
        if (tier == "ro" and spec.name == "postgres"
                and upper in {"SELECT", "WITH", "EXPLAIN"}
                and _locks_rows(_stripped_body(stmt))):
            tier = "rw"

        # A plain EXPLAIN of a write needs the write privilege too. PostgreSQL
        # checks the privileges of the wrapped statement when it plans it, so
        # `EXPLAIN UPDATE ...` with the read-only login fails with "permission
        # denied", although nothing runs. EXPLAIN ANALYZE of a write is refused
        # above, so only the plan reaches this point.
        if tier == "ro" and spec.name == "postgres" and upper == "EXPLAIN":
            inner = _explain_inner(_stripped_body(stmt))
            head = inner.split(None, 1)[0].upper().strip("(") if inner else ""
            if head in rw_keywords or (head == "WITH" and any(
                    _contains_keyword(inner or "", k) for k in rw_keywords)):
                tier = "rw"

        # A ClickHouse super-admin's table function, dictionary read or other
        # blocked function. The read-only login lacks the grants (READ ON URL,
        # measured 2026-12-19), so it runs at the ddl tier, in the elevated
        # role. Object storage asks first: a key in the text stays in the audit.
        if unrestricted and spec.name == "clickhouse" and upper != "EXPLAIN":
            ch_calls = _ast_module().clickhouse_elevated_calls(stmt.value)
            if ch_calls:
                tier = "ddl"
                storage = sorted(ch_calls & _ast_module().CH_STORAGE_FUNCS)
                if storage:
                    cost = _ch_storage_cost(storage)
                    if cost not in report.confirmations:
                        report.confirmations.append(cost)

        main_tier_set.add(tier)
        report.statements.append(StatementInfo(
            raw=stmt.value.strip().rstrip(";").strip(),
            rewritten=stmt.value.strip().rstrip(";").strip(),
            kind=tier,
            leading=upper,
        ))

    if not any(s.kind != "set" for s in report.statements) and not (
            session and spec.name == "postgres" and report.statements):
        report.blockers.append(
            "No main query found: this request has only SET statements. Add "
            "at least one SELECT, INSERT, UPDATE or other statement after the "
            "SET statements."
        )
        return report

    mains = [st for st in report.statements if st.kind != "set"]
    if unrestricted and spec.name == "postgres":
        blocker = _pg_session_statement_blocker(
            mains, wrapped=bool(report.txn_wrapper or report.txn_segments),
            session=session)
        if blocker:
            report.blockers.append(blocker)
            return report
    if unrestricted and spec.name == "mssql" and any(
            _MSSQL_TXN_INCOMPATIBLE_RE.match(code_text(st.raw)) for st in mains):
        if report.txn_wrapper:
            report.blockers.append(_MSSQL_AUTOCOMMIT_WRAP_MSG)
            return report
        if any(st.leading == "SAVE" for st in mains):
            report.blockers.append(_MSSQL_AUTOCOMMIT_SAVE_MSG)
            return report
        report.mssql_autocommit = True
        if len(mains) > 1:
            report.confirmations.append(_MSSQL_AUTOCOMMIT_COST)

    if report.txn_segments:
        report.confirmations.append(_TXN_SEGMENTS_COST)
    # A super-admin's script that holds a statement PostgreSQL refuses in a
    # transaction block runs in autocommit, one statement at a time (operator,
    # 2026-12-19). Nothing rolls back on a failure, so ask first.
    elif (unrestricted and spec.name == "postgres" and len(mains) > 1
            and any(is_txn_incompatible(st.rewritten) for st in mains)):
        report.confirmations.append(_SCRIPT_AUTOCOMMIT_COST)

    if len(main_tier_set) > 1 and unrestricted:
        # A super-admin's script runs as one request at its highest tier, as it
        # would in a desktop client (operator request, 2026-09-26). The rule
        # below exists so an approver reviews each statement at its own tier; a
        # super-admin's request has no approver, and the audit keeps every
        # statement with its own kind.
        report.main_tier = max(main_tier_set, key=_TIER_ORDER.index)
        report.rewritten_sql = ";\n".join(s.rewritten for s in report.statements) + ";"
        ast_blockers = _ast_module().check(sql, engine=engine, unrestricted=unrestricted)
        if ast_blockers:
            report.blockers.extend(ast_blockers)
        return report

    if len(main_tier_set) > 1:
        tiers = sorted(main_tier_set)
        report.blockers.append(
            f"Mixed-tier submission rejected: this request has statements at "
            f"different permission tiers ({', '.join(tiers)}). Split it into "
            f"separate requests, one for each tier. Then each request is "
            f"reviewed at its own tier. For example, send the SELECTs in one "
            f"request and the UPDATEs in another."
        )
        return report

    report.main_tier = next(iter(main_tier_set)) if main_tier_set else "ro"
    report.rewritten_sql = ";\n".join(s.rewritten for s in report.statements) + ";"

    # Final pass — AST-level dangerous-function + COPY PROGRAM + pg_sleep
    # checks (sqlglot, PostgreSQL dialect). Gated by
    # bot_config.ast_safety_enabled so an operator can flip it off when
    # chasing a false positive. The earlier regex / sqlparse layer
    # remains the primary defense; this is a second layer for things
    # the regex can't see (obfuscation, function-name calls inside
    # nested expressions, COPY PROGRAM, long pg_sleep).
    ast_blockers = _ast_module().check(sql, engine=engine, unrestricted=unrestricted)
    if ast_blockers:
        report.blockers.extend(ast_blockers)
    return report


_TIER_ORDER = ("ro", "rw", "ddl")


def _ast_module():
    # Not `_ast`: analyze() imports ast_safety AS `_ast` in its EXPLAIN
    # branches, which makes that name local to the whole function.
    from . import ast_safety  # local to keep the import boundary clean
    return ast_safety


def _ch_storage_cost(functions: list[str]) -> str:
    """The confirmation a ClickHouse super-admin reads before an object
    storage or URL table function."""
    return (f"This calls {', '.join(functions)}. QueryHub keeps the statement "
            f"text in its audit trail. Do not put an access key in it: use a "
            f"named collection.")


def _session_control_cost(functions: list[str]) -> str:
    """The confirmation a super-admin reads before a session-control call."""
    if "pg_drop_replication_slot" in functions:
        return ("This calls pg_drop_replication_slot. The slot is removed. A "
                "replica or a CDC task that reads from it stops and must be set "
                "up again.")
    if "pg_terminate_backend" in functions:
        return ("This calls pg_terminate_backend. The session that it names is "
                "disconnected, and its open transaction is rolled back. The "
                "uncommitted data is lost.")
    if "pg_cancel_backend" in functions:
        return ("This calls pg_cancel_backend. The query that runs in the "
                "session it names is stopped. A write in progress there is "
                "rolled back, and its data is lost.")
    if any(f.startswith("pg_create_") for f in functions):
        return ("This creates a replication slot. The server keeps all WAL "
                "until a reader uses the slot. An unused slot can fill the "
                "disk. Drop the slot when you no longer need it.")
    if "pg_reload_conf" in functions:
        return ("This calls pg_reload_conf. The server reads its configuration "
                "again. Every changed setting takes effect for all sessions.")
    return ("This calls pg_rotate_logfile. The server closes the current log "
            "file and starts a new one.")


def required_mode(sql: str, engine: str = "postgres",
                  unrestricted: bool = False) -> str:
    """Backward-compatible thin wrapper. Returns the main_tier from
    analyze() — 'ro' for empty / unrecognized / blocked queries.

    NOT an authorization input on its own. A BLOCKED query — a mixed-tier
    submission, `UPDATE` with no `WHERE`, an unparseable fragment — also reports
    'ro', so anything comparing this against a grant must call analyze() and
    return on `.blocked` FIRST. Every such caller does, and the ordering is
    pinned by tests/test_required_mode_ordering.py. Read on its own, treat this
    as a display label.

    `unrestricted` has to be forwarded for the same reason it exists on
    analyze(): without it a super-admin's procedural block is BLOCKED here, and
    a blocked query reports 'ro' by the rule above. Request 4116 stored
    `required_tier='ro'` for a script whose two statements are a DO block and a
    GRANT — the label on the record, and the value compared against the grant,
    both said read-only for a role creation. Execution re-derived `ddl`
    correctly, so nothing ran under the wrong credential; the stored tier was
    simply a lie about what was submitted.
    """
    rep = analyze(sql, engine=engine, unrestricted=unrestricted)
    return rep.main_tier if not rep.blocked else "ro"


# ---------- SET validation ----------

# Permissive parser for `[SET] [LOCAL] <param> = <value>`.
# We don't need the value's structure, just the param name.
# A super-admin's `SET ROLE <role>` (operator request, 2026-12-18): it lets
# them create objects as an application owner role. Only a role name.
_SET_ROLE_RE = re.compile(
    r'^\s*SET\s+(?:LOCAL\s+)?ROLE\s+(?P<role>[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")\s*$',
    re.IGNORECASE)

# A super-admin's SET (2026-12-19). The value of a parameter outside the
# allow-list is a plain value: words, numbers and quoted strings, separated by
# commas. PostgreSQL accepts nothing else in SET, so this refuses only a typo
# or an attempt to smuggle another statement.
_SET_VALUE_ITEM = r"""(?:[A-Za-z0-9_.+\-:/]+|'(?:[^']|'')*'|"(?:[^"]|"")+")"""
_SET_FREE_VALUE_RE = re.compile(
    rf"^{_SET_VALUE_ITEM}(?:\s*,\s*{_SET_VALUE_ITEM})*$")
_SET_FREE_VALUE_MSG = ("The value of `{param}` must be a word, a number or a "
                       "quoted string, for example `SET {param} = 'value'`.")
_SET_TIME_ZONE_RE = re.compile(
    r"^SET\s+(?:LOCAL\s+)?TIME\s+ZONE\s+(?P<value>.+)$",
    re.IGNORECASE | re.DOTALL)
# Logging and pgaudit parameters: refused in SET for everyone, as in ALTER
# SYSTEM / ALTER ROLE ... SET (`_silences_audit`).
_SET_AUDIT_PARAM_RE = re.compile(
    r"^(?:log_[a-z_]*|logging_collector|pgaudit\.[a-z_.]*)$", re.IGNORECASE)
# Who the session is. SET ROLE has its own form above.
_SET_IDENTITY_PARAMS = frozenset({"role", "session_authorization"})

_SET_RE = re.compile(
    r"^\s*SET\s+(?:LOCAL\s+|SESSION\s+)?"
    r"(?P<param>[a-zA-Z_][a-zA-Z0-9_.]*)\s*"
    r"(?:=|\bTO\b)",
    re.IGNORECASE,
)

# ---- SET value policy -------------------------------------------------------
# Allow-listing the parameter NAME isn't enough: `SET LOCAL statement_timeout=0`
# would DISABLE the query timeout, and `work_mem='100GB'` would invite an OOM.
# So each safe param also gets a value policy (type + bound). Params in the
# allowlist but absent here (e.g. a custom bot_config addition) are left to the
# operator — the value passes unchecked.
_DURATION_MS_MAX = {                       # user may tighten, never disable/raise past this
    "statement_timeout": 600_000,          # 10 min — above query_timeout_sec (300s)
    "lock_timeout": 600_000,
    "idle_in_transaction_session_timeout": 600_000,
}
_SIZE_KB_MAX = {
    "work_mem": 262_144,                   # 256 MB (per sort/hash node — keep modest)
    "effective_cache_size": 67_108_864,    # 64 GB (planner hint, not an allocation)
}
_BOOL_PARAMS = {
    "enable_seqscan", "enable_indexscan", "enable_bitmapscan", "enable_hashjoin",
    "enable_mergejoin", "enable_nestloop", "enable_indexonlyscan", "geqo", "jit",
}
_FLOAT_MAX = {
    "random_page_cost": 1e10, "seq_page_cost": 1e10, "cpu_tuple_cost": 1e10,
    "cpu_index_tuple_cost": 1e10, "cpu_operator_cost": 1e10,
}
_INT_RANGE = {
    "default_statistics_target": (1, 10_000),
    "geqo_threshold": (2, 2_147_483_647),
    "from_collapse_limit": (1, 2_147_483_647),
    "join_collapse_limit": (1, 2_147_483_647),
}
_DUR_UNIT_MS = {"us": 0.001, "ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000, "d": 86_400_000}
_SIZE_UNIT_KB = {"b": 1 / 1024, "kb": 1, "mb": 1024, "gb": 1024 * 1024, "tb": 1024 * 1024 * 1024}
_DUR_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(us|ms|s|min|h|d)?$", re.IGNORECASE)
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb)?$", re.IGNORECASE)


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] in "'\"" and v[-1] == v[0]:
        return v[1:-1].strip()
    return v


def _parse_pg_duration_ms(v: str) -> float | None:
    m = _DUR_RE.match(_unquote(v))
    if not m:
        return None
    return float(m.group(1)) * _DUR_UNIT_MS[(m.group(2) or "ms").lower()]  # bare = ms


def _parse_pg_size_kb(v: str) -> float | None:
    m = _SIZE_RE.match(_unquote(v))
    if not m:
        return None
    return float(m.group(1)) * _SIZE_UNIT_KB[(m.group(2) or "kb").lower()]  # bare = kB


def _validate_set_value(param: str, raw: str,
                        max_ms: int | None = None) -> tuple[bool, str]:
    """Validate the VALUE of an allow-listed SET param. Returns (ok, err).

    `max_ms` raises the upper bound of a duration param. The super-admin path
    passes it (`long_run.max_sec`)."""
    val = _unquote(raw)
    if param in _DURATION_MS_MAX:
        limit_ms = max(_DURATION_MS_MAX[param], max_ms or 0)
        ms = _parse_pg_duration_ms(raw)
        if ms is None:
            return False, (f"`{param}` must be a duration, for example 5000, "
                           f"'30s' or '2min'.")
        if ms <= 0:
            return False, (f"`{param} = {val}` would DISABLE the limit. A value "
                           f"of 0 (unlimited) is not allowed, because it removes "
                           f"a safety timeout.")
        if ms > limit_ms:
            return False, (f"`{param} = {val}` exceeds the maximum of "
                           f"{limit_ms} ms.")
        return True, ""
    if param in _SIZE_KB_MAX:
        kb = _parse_pg_size_kb(raw)
        if kb is None:
            return False, (f"`{param}` must be a size, for example 65536, "
                           f"'64MB' or '1GB'.")
        if kb <= 0:
            return False, f"`{param} = {val}` must be a positive size."
        if kb > _SIZE_KB_MAX[param]:
            return False, (f"`{param} = {val}` exceeds the maximum of "
                           f"{_SIZE_KB_MAX[param]} kB ({_SIZE_KB_MAX[param] // 1024} MB).")
        return True, ""
    if param in _BOOL_PARAMS:
        if val.lower() not in {"on", "off", "true", "false", "yes", "no", "1", "0"}:
            return False, f"`{param}` must be on/off (boolean)."
        return True, ""
    if param in _FLOAT_MAX:
        try:
            f = float(val)
        except ValueError:
            return False, f"`{param}` must be a number."
        if f < 0 or f != f or f > _FLOAT_MAX[param]:
            return False, f"`{param} = {val}` is out of the allowed range."
        return True, ""
    if param in _INT_RANGE:
        try:
            i = int(val)
        except ValueError:
            return False, f"`{param}` must be an integer."
        lo, hi = _INT_RANGE[param]
        if not (lo <= i <= hi):
            return False, f"`{param} = {val}` must be between {lo} and {hi}."
        return True, ""
    return True, ""   # allow-listed but no value policy → operator's call


# One schema name in a search_path list: a bare identifier, a double-quoted
# one ("$user" included), or a single-quoted literal holding either.
_SEARCH_PATH_ITEM = re.compile(
    r'^(?:[A-Za-z_][A-Za-z0-9_$]*|"(?:[^"]|"")+"|\'(?:[^\']|\'\')+\')$')


def _validate_search_path(value: str) -> tuple[bool, str]:
    """A super-admin's `SET search_path`: a list of schema names, nothing else.

    The executor pins search_path so another schema cannot shadow a built-in
    (CVE-2018-1058). A super-admin may name their own schemas, as in a desktop
    client, and the rewrite to SET LOCAL keeps it inside the one request."""
    items = [p.strip() for p in (value or "").split(",")]
    if not items or len(items) > 16 or not all(_SEARCH_PATH_ITEM.match(p) for p in items):
        return False, ("`search_path` must be a comma-separated list of schema "
                       "names, for example `SET search_path = app, public`.")
    return True, ""


# A request's default schema: one plain identifier, nothing quoted. The
# executor and pre-flight put it into search_path, so the rule is strict.
# fullmatch, not `$`: `$` also matches before a trailing newline.
_DEFAULT_SCHEMA = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}")


def valid_default_schema(name: str | None) -> bool:
    """True when `name` is one plain schema name of 1-63 characters."""
    return bool(name) and _DEFAULT_SCHEMA.fullmatch(name or "") is not None


def quote_schema(name: str) -> str:
    """`name` as a double-quoted identifier. Call valid_default_schema first."""
    return '"' + name.replace('"', '""') + '"'


def _validate_set(stmt_text: str, allowed: set[str],
                  unrestricted: bool = False) -> tuple[bool, str, str]:
    """Validate a SET statement. Returns (ok, rewritten_text, err).
    On success, `rewritten_text` is the user's text with `SET ` rewritten
    to `SET LOCAL ` (idempotent — preserves explicit `SET LOCAL`).
    `SESSION` form is rejected (we don't want session-scope changes).

    `unrestricted` (the super-admin path) also accepts `search_path`, with a
    value that is only a list of schema names (operator request, 2026-09-26).
    Since 2026-12-19 it accepts any parameter, `SET SESSION` and
    `SET TIME ZONE` too, all rewritten to SET LOCAL. A logging or pgaudit
    parameter stays refused for everyone (`_silences_audit`)."""
    text = _strip_sql_comments(stmt_text).strip().rstrip(";").strip()
    if unrestricted:
        # The rewrite to SET LOCAL below keeps it inside the one request.
        text = re.sub(r"^SET\s+SESSION\s+", "SET ", text, count=1,
                      flags=re.IGNORECASE)
        tz = _SET_TIME_ZONE_RE.match(text)
        if tz:
            if not _SET_FREE_VALUE_RE.match(tz.group("value").strip()):
                return False, "", _SET_FREE_VALUE_MSG.format(param="TIME ZONE")
            return True, f"SET LOCAL TIME ZONE {tz.group('value').strip()}", ""
    if re.match(r"^\s*SET\s+SESSION\b", text, flags=re.IGNORECASE):
        return False, "", (
            "SET SESSION is not allowed. Use `SET LOCAL <param> = <value>`, "
            "which lasts for one transaction. QueryHub changes a plain `SET` "
            "to `SET LOCAL` automatically."
        )

    role = _SET_ROLE_RE.match(text) if unrestricted else None
    if role:
        return True, f"SET LOCAL ROLE {role.group('role')}", ""

    m = _SET_RE.match(text)
    if not m:
        return False, "", (
            "QueryHub could not parse this SET statement. Use "
            "`SET LOCAL <param> = <value>`, or a plain `SET <param> = <value>`. "
            "QueryHub adds LOCAL to a plain SET."
        )

    param = m.group("param").lower()
    search_path = unrestricted and param == "search_path"
    if _SET_AUDIT_PARAM_RE.match(param):
        return False, "", (
            f"Changing the `{param}` logging setting is blocked for every user, "
            f"super-admins included. The audit trail is the reason to run SQL "
            f"through QueryHub. If you intend this change, make it outside "
            f"QueryHub.")
    if unrestricted and param not in allowed and not search_path:
        if param in _SET_IDENTITY_PARAMS:
            return False, "", (
                f"SET `{param}` is not allowed. Use `SET ROLE <role>` to run "
                f"as another role.")
        value = text[m.end():].strip()
        if not _SET_FREE_VALUE_RE.match(value):
            return False, "", _SET_FREE_VALUE_MSG.format(param=param)
        rewritten = re.sub(r"^\s*SET\s+(?!LOCAL\b)", "SET LOCAL ", text,
                           count=1, flags=re.IGNORECASE)
        return True, rewritten, ""
    if param not in allowed and not search_path:
        return False, "", (
            f"SET parameter `{param}` is not allowed. You can set only a small "
            f"list of safe tuning parameters, for example work_mem and "
            f"statement_timeout. If you need this parameter, contact the DBA "
            f"team."
        )

    # Validate the VALUE (type + bound) so an allow-listed param can't be
    # abused: statement_timeout=0 (disable the timeout), work_mem='100GB', etc.
    value = text[m.end():].strip()
    # A super-admin may run a long statement (VACUUM FULL, CREATE INDEX):
    # the duration bound is `super_admin_timeout_max_sec` (operator,
    # 2026-12-20). 0 (no limit) stays refused.
    max_ms = None
    if unrestricted and param in _DURATION_MS_MAX:
        from . import long_run
        max_ms = long_run.max_sec() * 1000
    ok_v, err_v = (_validate_search_path(value) if search_path
                   else _validate_set_value(param, value, max_ms=max_ms))
    if not ok_v:
        return False, "", err_v

    # Auto-rewrite: ensure LOCAL after SET. Idempotent.
    rewritten = re.sub(
        r"^\s*SET\s+(?!LOCAL\b)", "SET LOCAL ", text,
        count=1, flags=re.IGNORECASE,
    )
    return True, rewritten, ""


# ---------- statement utilities ----------

def _first_word_from_statement(stmt: Statement) -> str | None:
    text = _strip_sql_comments(stmt.value).lstrip(" \t\r\n;(")
    m = re.match(r"([A-Za-z][A-Za-z0-9_]*)", text)
    return m.group(1) if m else None


def _extract_where_text(stmt: Statement) -> str | None:
    from sqlparse.sql import Where
    for tok in stmt.tokens:
        if isinstance(tok, Where):
            text = tok.value.strip()
            return re.sub(r"^WHERE\s+", "", text, count=1, flags=re.IGNORECASE)
    return None


# A password written into SQL -- CREATE / ALTER ROLE ... PASSWORD '...', T-SQL's
# WITH PASSWORD = N'...' -- is the one literal nobody reading the statement
# needs: an approver judges the statement, not the password. Same marker as
# migration 100's trigger, so text masked here and text the trigger masked read
# the same. The keyword anchors the match, so a literal that merely looks like
# a password is left alone, and `PASSWORD NULL` has nothing to mask.
PASSWORD_MASK = "'***REDACTED***'"
_PASSWORD_LITERAL = re.compile(
    r"(\b(?:ENCRYPTED\s+)?PASSWORD\s*=?\s*)"
    r"(?:E'(?:[^'\\]|\\.|'')*'"          # E'..', backslash escapes
    r"|N?'(?:[^']|'')*'"                  # '..' and T-SQL N'..', '' escapes
    r"|(\$[A-Za-z_0-9]*\$).*?\2)",         # $tag$..$tag$
    re.I | re.S)


def mask_password_literals(sql: str | None) -> str:
    """`sql` with every password literal replaced by PASSWORD_MASK."""
    if not sql:
        return sql or ""
    return _PASSWORD_LITERAL.sub(lambda m: m.group(1) + PASSWORD_MASK, sql)


def mask_password_literals_in(obj: Any) -> Any:
    """A copy of `obj` with every password literal in a string value masked.

    Walks dicts and lists. Dict keys, numbers, booleans and None stay as they
    are. The input is not changed.
    """
    if isinstance(obj, str):
        return mask_password_literals(obj)
    if isinstance(obj, dict):
        return {k: mask_password_literals_in(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_password_literals_in(v) for v in obj]
    return obj


_MASKED_PASSWORD = re.compile(
    r"\bPASSWORD\s*=?\s*N?'\*\*\*REDACTED\*\*\*'", re.I)


def has_masked_password(sql: str | None) -> bool:
    """Whether `sql` sets a password to the mask itself.

    What a statement copied back out of QueryHub looks like. Run as it stands,
    it would make `***REDACTED***` somebody's password.
    """
    return bool(sql) and bool(_MASKED_PASSWORD.search(sql))


def code_text(sql: str) -> str:
    """`sql` with comments and string literals blanked out.

    For keyword scans that must not fire on prose. A raw regex over the
    statement text cannot tell code from a note about code: a read-only query
    was escalated to manual DBA execution because a Turkish comment read
    "CONCURRENTLY'siz unique index" — a sentence that says the index is built
    WITHOUT it. String literals go too, so `SELECT 'run this CONCURRENTLY'`
    cannot trip the same wire.

    Tokens are replaced by spaces rather than deleted so offsets stay usable
    and adjacent words cannot fuse into one.
    """
    out: list[str] = []
    for tok in sqlparse.parse(sql or "")[0].flatten() if (sql or "").strip() else []:
        if tok.ttype in sqlparse.tokens.Comment or tok.ttype in sqlparse.tokens.String:
            out.append(" " * len(tok.value))
        else:
            out.append(tok.value)
    return "".join(out)


def _has_real_tokens(stmt: Statement) -> bool:
    for tok in stmt.flatten():
        if tok.is_whitespace:
            continue
        if tok.ttype in sqlparse.tokens.Comment:
            continue
        if tok.ttype is sqlparse.tokens.Punctuation and tok.value == ";":
            continue
        return True
    return False


def _extract_merge_on_text(sql: str, spec) -> str | None:
    """The ON condition of a MERGE, as SQL text, or None if absent.

    Uses sqlglot rather than sqlparse: sqlparse has no MERGE grammar, so the
    ON condition is just loose tokens there. Falls back to a regex slice when
    the dialect can't parse it, so an unparseable MERGE is treated as having no
    usable ON condition (and refused) rather than silently skipping the check."""
    import sqlglot
    from sqlglot import exp

    try:
        stmt = sqlglot.parse_one(sql, read=spec.sqlglot_dialect)
    except Exception:
        stmt = None
    if stmt is not None:
        merge = stmt if isinstance(stmt, exp.Merge) else stmt.find(exp.Merge)
        if merge is not None:
            on = merge.args.get("on")
            if on is not None:
                return on.sql(dialect=spec.sqlglot_dialect)
            return None
    m = re.search(r"\bON\b(.+?)(?:\bWHEN\b|$)", sql, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else None


def _check_set_config_calls(sql: str, spec, set_allowed=None) -> list[str]:
    """Apply the SET allow-list + value policy to `set_config()` calls.

    `set_config(param, value, is_local)` changes a GUC exactly like `SET`, so
    it must obey the same rules. Both arguments must be literals — a computed
    parameter name can't be policy-checked, so it is refused. sqlglot resolves
    `pg_catalog.set_config` to the same Anonymous name, so the qualified form
    is covered too. Returns a list of blockers (empty = allowed)."""
    import sqlglot
    from sqlglot import exp

    try:
        parsed = sqlglot.parse(sql, read=spec.sqlglot_dialect)
    except Exception:
        return []          # unparseable SQL is ast_safety's call, not ours
    if set_allowed is None:
        set_allowed = _load_set_allowed()

    out: list[str] = []
    for stmt in parsed:
        if stmt is None:
            continue
        for call in stmt.find_all(exp.Anonymous):
            from . import ast_safety as _ast
            if _ast.anon_name(call) != "set_config":
                continue
            args = call.expressions
            if len(args) < 2 or not all(
                    isinstance(a, exp.Literal) for a in args[:2]):
                out.append(
                    "`set_config()` with a computed parameter or value is "
                    "blocked. The safety policy can check only literal "
                    "settings. Use `SET LOCAL <param> = <value>` instead.")
                continue
            param = str(args[0].this).strip().lower()
            value = str(args[1].this)
            if param not in set_allowed:
                out.append(
                    f"`set_config('{param}', ...)` is blocked: `{param}` is "
                    f"not on the list of allowed settings. The same rule "
                    f"applies to `SET LOCAL {param}`. Allowed: "
                    f"{', '.join(sorted(set_allowed))}.")
                continue
            ok, err = _validate_set_value(param, value)
            if not ok:
                out.append(f"`set_config('{param}', '{value}')`: {err}")
    return out


def _backslash_escape_in_literal(sql: str) -> str | None:
    """The literal that makes sqlparse and the engine read different SQL, or None.

    Reproduced on a live PostgreSQL 2026-07-30, temp table, rolled back:

        submitted : UPDATE accounts SET balance = 0, note = '\\' --' WHERE id = 42
        analyze() : blocked=False, tier=rw, one statement, WHERE id = 42 SEEN
        engine    : updated 3 of 3 rows -- the whole table

    Under `standard_conforming_strings = on` (the default since PG 9.1, and the
    only mode this product supports) a backslash inside a normal literal is just
    a character, so `'\\'` is a COMPLETE one-character string and the `--` that
    follows opens a comment which swallows the rest of the line, WHERE included.
    sqlparse instead treats `\\'` as an escaped quote, keeps the literal open,
    and hands the classifier a statement whose WHERE looks present. The approving
    DBA reads a WHERE the engine never sees.

    The existing statement-count gate cannot fire here: both parsers agree there
    is exactly ONE statement. Only the meaning differs.

    So the rule is about the tokenizer, not the count: inside a normal
    single-quoted literal, a backslash immediately before a quote is refused. It
    is never NEEDED — the SQL escape for a quote is `''` in both PostgreSQL and
    T-SQL — and where a trailing backslash is genuinely wanted, `E'\\\\'`
    states it unambiguously to both readers.

    Dollar-quoted bodies and E-strings are skipped: inside them the backslash has
    its own agreed meaning and neither parser is misled.
    """
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # $tag$ ... $tag$ — no escape processing inside, both parsers agree.
        if ch == "$":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                end = sql.find(tag, i + len(tag))
                i = n if end == -1 else end + len(tag)
                continue
        if ch == '"':                      # quoted identifier: no \ escapes
            j = sql.find('"', i + 1)
            i = n if j == -1 else j + 1
            continue
        if ch == "'":
            # E'...' asks for backslash escapes explicitly; both readers honour it.
            explicit = i > 0 and sql[i - 1] in "eE" and (
                i == 1 or not (sql[i - 2].isalnum() or sql[i - 2] == "_"))
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":   # '' is an escaped quote
                        j += 2
                        continue
                    break
                if sql[j] == "\\" and not explicit and j + 1 < n and sql[j + 1] == "'":
                    return sql[i:min(j + 2, n)]
                j += 1
            i = j + 1
            continue
        i += 1
    return None


def _backslash_before_quote_in_name(sql: str) -> str | None:
    """The quoted name that sqlparse and the engine end at different places,
    or None.

    The string-literal case of `_backslash_escape_in_literal`, for a name.
    sqlparse reads `\\"` inside a quoted name as an escaped quote and keeps
    the name open. PostgreSQL and SQL Server end the name at that quote. Measured
    on PostgreSQL 17:

        submitted : UPDATE t AS "x\\" SET v = 0 --" SET v = 0 WHERE id = 1
        analyze() : blocked=False, tier=rw, one statement, WHERE id = 1 SEEN
        engine    : updated 5 of 5 rows

    To the engine the alias is `x\\`, and `--` opens a comment that holds
    the second SET and the WHERE. Both parsers count one statement, so the
    count gate cannot fire.

    The text is read with the sqlparse lexer, because the differential exists
    only where sqlparse saw a name. A quoted-name token that holds a backslash
    before a quote, and goes on after that quote, is refused. The same
    characters in a literal, a dollar-quoted body or a comment are text.

    A name that ends with a backslash stays allowed when no later quote
    follows it: `SELECT "odd\\" AS c FROM t`. sqlparse then finds no other
    place to end the name and ends it where the engine does.
    """
    if not sql or '\\"' not in sql:
        return None
    for ttype, value in _sqlparse_lexer.tokenize(sql):
        # value[:-1]: the last quote of the token ends the name for both
        # readers. Only a backslash-quote before it was read as an escape.
        if (ttype in sqlparse.tokens.String.Symbol and value.startswith('"')
                and '\\"' in value[:-1]):
            return value[:value.index('\\"') + 2]
    return None


def _statement_count_disagrees(sql: str, spec) -> bool:
    """True when sqlparse and the engine's own parser split `sql` into a
    different number of statements — the signature of a parser differential
    (see the gate in analyze()).

    Counts only statements with real content on both sides, so trailing
    semicolons and comment-only chunks don't create phantom mismatches. A
    sqlglot parse failure returns False (no *disagreement* was established):
    unparseable SQL is ast_safety's job — it rejects it outright — and
    treating a parser gap as a differential here would block legitimate
    engine-specific syntax that sqlglot doesn't model yet."""
    import sqlglot
    from sqlglot import expressions as sqlglot_exp

    try:
        parsed = sqlglot.parse(sql, read=spec.sqlglot_dialect)
    except Exception:
        return False
    # Both sides must count only statements that carry real SQL. sqlglot parses a
    # trailing comment into its own node — `SELECT 1; -- note` becomes
    # [Select, Semicolon(comments=[' note'])] — while sqlparse keeps the comment
    # attached to the statement it follows. Comparing raw counts therefore
    # blocked `UPDATE ... WHERE id = 1; -- ticket QH-42`: ordinary SQL, and a
    # false positive bad enough to make the whole gate look broken.
    #
    # The test is STRUCTURAL, not textual. Filtering on the rendered SQL looks
    # equivalent and is not: `s.sql()` without a dialect cannot render a T-SQL
    # `EXECUTE` node, returns an empty string, and the smuggled
    # `EXEC xp_cmdshell` node would be dropped as if it were a comment — turning
    # a false positive into a false negative on exactly the payload this gate
    # exists for. A comment-only node is an argument-less Semicolon; nothing
    # else is.
    engine_stmts = [
        s for s in parsed
        if s is not None and not (isinstance(s, sqlglot_exp.Semicolon)
                                  and not s.args)
    ]
    if not engine_stmts:
        return False
    sqlparse_stmts = [s for s in sqlparse.parse(sql) if _has_real_tokens(s)]
    return len(engine_stmts) != len(sqlparse_stmts)


def _raw_body(stmt: Statement) -> str:
    """Statement text with comments stripped but string literals INTACT —
    safe to hand to a real SQL parser. Unlike `_stripped_body` (which also
    removes literals for keyword scanning), this still parses: stripping
    literals turns `x = 'a'::uuid AND y IN ('p','q')` into `x = ::uuid AND
    y IN (,)`, which no parser accepts."""
    return _strip_sql_comments(stmt.value).strip()


def _stripped_body(stmt: Statement) -> str:
    raw = _strip_sql_comments(stmt.value)
    out: list[str] = []
    in_string = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "'":
            if in_string and i + 1 < n and raw[i + 1] == "'":
                i += 2
                continue
            in_string = not in_string
            i += 1
            continue
        if in_string:
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _contains_keyword(text: str, keyword: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}\b", text,
                     flags=re.IGNORECASE) is not None


# ---------- tautology detection ----------
#
# Two layers, because they fail in different directions.
#
# The text layer below (_expr_always_true and friends) works on the raw WHERE
# string. It is robust — it runs even when the SQL doesn't parse and when the
# AST pass is turned off — but it can only recognise shapes someone wrote a
# pattern for, so it misses anything phrased differently: `id IS NOT NULL OR id
# IS NULL`, `EXISTS (SELECT 1)`, `1 BETWEEN 0 AND 2`, `random() < 2`,
# `COALESCE(NULL,1)=1`, `id IN (SELECT id FROM t)`. Each of those is `WHERE
# TRUE` over the whole table, and each one passed.
#
# The AST layer (_where_ast_has_no_row_filter) closes that class structurally:
# instead of matching text it asks whether the predicate can distinguish one row
# from another at all. That single question covers most of the list, because a
# WHERE that never mentions a column evaluates identically for every row.
#
# The guard is an assist, not the last line of defence — a DBA still reads the
# statement. But a tool that advertises "always-true WHERE is blocked" and then
# waves through `WHERE id IS NOT NULL OR id IS NULL` is worse than one that
# never claimed it, because it buys the reviewer's trust.

def _where_is_always_true(where_text: str) -> bool:
    cleaned = _strip_sql_comments(where_text).strip()
    cleaned = cleaned.rstrip(";").strip()
    if not cleaned:
        return False
    if _expr_always_true(cleaned):
        return True
    return _where_ast_has_no_row_filter(cleaned)


def _where_ast_has_no_row_filter(where_text: str) -> bool:
    """True when the predicate provably cannot select a subset of rows.

    Parsed with sqlglot, so this is about structure rather than spelling. Three
    rules, each conservative — every one of them is "this cannot filter", not
    "this looks suspicious":

      1. No column reference anywhere in the predicate. Then it evaluates the
         same for every row, so the statement touches all rows or none:
         `EXISTS (SELECT 1)`, `1 BETWEEN 0 AND 2`, `random() < 2`,
         `COALESCE(NULL,1)=1`. Provably-false predicates are excluded — those
         touch nothing, and calling them "always true" would be a lie.
      2. A column IS NULL OR'd with the same column IS NOT NULL — every row
         satisfies one of the two.
      3. `col IN (SELECT col FROM ...)` where the subquery selects the same
         bare column with no WHERE of its own: satisfied by every row whose
         column is non-null, i.e. not a filter.

    Anything this can't parse falls through to False and the text layer's
    verdict stands: an unparseable WHERE must not become a free pass.
    """
    try:
        import sqlglot
        from sqlglot import exp
    except Exception:
        return False

    try:
        # Wrap so a bare condition parses; SELECT 1 contributes no columns.
        tree = sqlglot.parse_one(f"SELECT 1 WHERE {where_text}", read="postgres")
    except Exception:
        return False
    if tree is None:
        return False
    where = tree.find(exp.Where)
    if where is None or where.this is None:
        return False
    cond = where.this

    # Rule 1 — nothing in here varies per row.
    if not list(cond.find_all(exp.Column)):
        # `WHERE 1=0` affects no rows; blocking it as always-true would be
        # both wrong and confusing. The text layer knows the false shapes.
        if _expr_always_false(where_text):
            return False
        return True

    def _or_operands(node):
        if isinstance(node, exp.Paren):
            return _or_operands(node.this)
        if isinstance(node, exp.Or):
            return _or_operands(node.left) + _or_operands(node.right)
        return [node]

    def _null_check(node):
        """(column_sql, negated) for `x IS NULL` / `x IS NOT NULL`.

        sqlglot has spelled `IS NOT NULL` two different ways: as an outer
        `Not` wrapping an `Is` (<= 30.10), and as the `Is` node carrying
        `negate=True` (>= 30.11). Read BOTH. This is not defensive padding —
        when only the old shape was handled, a newer sqlglot made
        `WHERE id IS NOT NULL OR id IS NULL` look like the same plain
        `IS NULL` twice, the tautology went unrecognised, and a full-table
        UPDATE stopped being blocked. A parser upgrade must not be able to
        quietly widen what this gate lets through.
        """
        if isinstance(node, exp.Paren):
            return _null_check(node.this)
        negated = False
        if isinstance(node, exp.Not):
            negated, node = True, node.this
            if isinstance(node, exp.Paren):
                node = node.this
        if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
            if node.args.get("negate"):
                negated = not negated       # NOT (x IS NOT NULL) is x IS NULL
            col = node.this
            if isinstance(col, exp.Column):
                return col.sql(dialect="postgres").lower(), negated
        return None

    # Rule 2 — `x IS NULL OR x IS NOT NULL` covers every row.
    operands = _or_operands(cond)
    if len(operands) > 1:
        seen: dict[str, set[bool]] = {}
        for op in operands:
            found = _null_check(op)
            if found is None:
                continue
            seen.setdefault(found[0], set()).add(found[1])
        if any(len(v) == 2 for v in seen.values()):
            return True

    # Rule 3 — membership in a subquery that selects the same column unfiltered.
    for node in [cond, *cond.find_all(exp.In)]:
        if not isinstance(node, exp.In):
            continue
        left = node.this
        query = node.args.get("query")
        if not isinstance(left, exp.Column) or query is None:
            continue
        select = query.this if isinstance(query, exp.Subquery) else query
        if not isinstance(select, exp.Select):
            continue
        if select.args.get("where") is not None:
            continue
        projections = select.expressions or []
        if len(projections) != 1 or not isinstance(projections[0], exp.Column):
            continue
        if projections[0].name.lower() == left.name.lower():
            return True

    # Rule 4 — a reflexive comparison of an expression with ITSELF.
    #
    # The text layer already caught the bare `id = id` via a backreference, and
    # that made the guard look finished. It is not: the backreference only
    # matches a plain identifier, so every wrapped form walked straight through —
    # `id::text = id::text`, `(id) = (id)`, `upper(name) = upper(name)`,
    # `abs(id) = abs(id)`, `COALESCE(id,0) = COALESCE(id,0)`,
    # `CAST(id AS text) = CAST(id AS text)`, `id >= id`,
    # `id IS NOT DISTINCT FROM id`. Eleven of thirteen probe payloads.
    #
    # `DELETE FROM t WHERE id::text = id::text` deletes every row whose id is
    # not null, which on a primary key is the whole table — the exact outcome
    # this guard claims to prevent, and the README lists it as part of the
    # security model.
    #
    # Comparing the two sides' rendered SQL rather than their text catches every
    # wrapping, because sqlglot normalises spelling: `(id)` and `id` render the
    # same, `CAST(id AS text)` and `id::text` both render as a Cast. Only
    # operators that are TRUE when both sides are equal belong here — `<>`, `<`
    # and `>` are false in that case, and `IS DISTINCT FROM` likewise, so
    # including them would reject legitimate always-false predicates.
    def _unparen(node):
        # `((id)) = (id)` is still a self-comparison; the two sides only render
        # differently because of how many redundant parens each side carries.
        while isinstance(node, exp.Paren) and node.this is not None:
            node = node.this
        return node

    reflexive = (exp.EQ, exp.GTE, exp.LTE, exp.NullSafeEQ)

    def _self_comparison(node) -> bool:
        if not isinstance(node, reflexive):
            return False
        left, right = _unparen(node.this), _unparen(node.expression)
        if left is None or right is None:
            return False
        try:
            return (left.sql(dialect="postgres").strip().lower()
                    == right.sql(dialect="postgres").strip().lower())
        except Exception:
            return False  # unrenderable in this dialect: no claim either way

    # Rule 5 — a pattern match that matches everything.
    #
    # `col LIKE '%'` and `col SIMILAR TO '%'` are true for every non-null value,
    # so they filter exactly as much as `col IS NOT NULL` and read like a real
    # predicate. Only a literal all-wildcard pattern counts; `'%abc%'` is a real
    # filter.
    def _matches_everything(node) -> bool:
        if not isinstance(node, (exp.Like, exp.ILike, exp.SimilarTo)):
            return False
        pattern = node.expression
        return (isinstance(pattern, exp.Literal) and pattern.is_string
                and bool(pattern.this) and set(pattern.this) <= {"%"})

    # Rules 4 and 5 have to respect boolean structure, not just scan for a
    # matching node anywhere in the tree. `find_all` did the latter, and it was
    # wrong in the safe direction for OR and the UNSAFE-to-usability direction
    # for AND: `UPDATE t SET a=1 WHERE 1=1 AND id=5` was rejected even though
    # `id=5` constrains the rows perfectly well. Padding a WHERE with `1=1` is
    # ordinary generated-SQL practice and is explicitly allowed.
    #
    # So walk the operators:
    #   AND — always true only if BOTH sides are; one real filter is enough to
    #         constrain the statement.
    #   OR  — always true if EITHER side is; a tautology anywhere in a
    #         disjunction makes the whole predicate match every row.
    def _tautology(node) -> bool:
        node = _unparen(node)
        if isinstance(node, exp.And):
            return _tautology(node.left) and _tautology(node.right)
        if isinstance(node, exp.Or):
            return _tautology(node.left) or _tautology(node.right)
        return _self_comparison(node) or _matches_everything(node)

    return _tautology(cond)


def _expr_always_true(expr: str) -> bool:
    expr = expr.strip()
    expr = _strip_redundant_outer_parens(expr)

    or_parts = _split_top_level(expr, "OR")
    if len(or_parts) > 1:
        return any(_expr_always_true(p) for p in or_parts)

    and_parts = _split_top_level(expr, "AND")
    if len(and_parts) > 1:
        return all(_expr_always_true(p) for p in and_parts)

    not_match = re.match(r"^NOT\s+(.+)$", expr, flags=re.IGNORECASE)
    if not_match:
        return _expr_always_false(not_match.group(1).strip())

    return _atom_is_tautology(expr)


def _expr_always_false(expr: str) -> bool:
    expr = _strip_redundant_outer_parens(expr.strip())
    norm = _normalize_atom(expr)
    if norm in {"false", "0"}:
        return True
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)=(-?\d+(?:\.\d+)?)", norm)
    if m and m.group(1) != m.group(2):
        return True
    m = re.fullmatch(r"'([^']*)'='([^']*)'", norm)
    if m and m.group(1) != m.group(2):
        return True
    return False


def _atom_is_tautology(atom: str) -> bool:
    norm = _normalize_atom(atom)
    if norm in {"true", "1"}:
        return True

    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)=(-?\d+(?:\.\d+)?)", norm)
    if m and m.group(1) == m.group(2):
        return True

    m = re.fullmatch(r"'([^']*)'='([^']*)'", norm)
    if m and m.group(1) == m.group(2):
        return True

    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:<>|!=)(-?\d+(?:\.\d+)?)", norm)
    if m and m.group(1) != m.group(2):
        return True

    m = re.fullmatch(r"'([^']*)'(?:<>|!=)'([^']*)'", norm)
    if m and m.group(1) != m.group(2):
        return True

    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(>=|<=|>|<)(-?\d+(?:\.\d+)?)", norm)
    if m:
        a, op, b = float(m.group(1)), m.group(2), float(m.group(3))
        if op == ">" and a > b:
            return True
        if op == ">=" and a >= b:
            return True
        if op == "<" and a < b:
            return True
        if op == "<=" and a <= b:
            return True

    m = re.fullmatch(r"([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)?)=\1", norm)
    if m:
        return True

    return False


def _normalize_atom(atom: str) -> str:
    out = []
    in_string = False
    for ch in atom:
        if ch == "'":
            in_string = not in_string
            out.append(ch)
        elif in_string:
            out.append(ch)
        elif ch.isspace():
            continue
        else:
            out.append(ch.lower())
    return "".join(out)


def _strip_sql_comments(text: str) -> str:
    result = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            result.append(ch)
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        result.append("''")
                        i += 2
                        continue
                    result.append("'")
                    i += 1
                    break
                result.append(text[i])
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            while i < n and text[i] != "\n":
                i += 1
            continue
        result.append(ch)
        i += 1
    return "".join(result)


def _strip_redundant_outer_parens(expr: str) -> str:
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        outer_match = True
        for i, ch in enumerate(expr):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(expr) - 1:
                    outer_match = False
                    break
        if not outer_match:
            break
        expr = expr[1:-1].strip()
    return expr


def _split_top_level(expr: str, keyword: str) -> list[str]:
    pattern = re.compile(rf"\b{re.escape(keyword)}\b", flags=re.IGNORECASE)
    parts: list[str] = []
    depth = 0
    in_string = False
    i = 0
    last = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'":
            if in_string and i + 1 < n and expr[i + 1] == "'":
                i += 2
                continue
            in_string = not in_string
            i += 1
            continue
        if in_string:
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            i += 1
            continue
        if depth == 0:
            m = pattern.match(expr, i)
            if m:
                start, end = m.span()
                before_ok = (start == 0 or expr[start - 1].isspace()
                             or expr[start - 1] == ")")
                after_ok = (end == n or expr[end].isspace()
                            or expr[end] == "(")
                if before_ok and after_ok:
                    parts.append(expr[last:start].strip())
                    last = end
                    i = end
                    continue
        i += 1
    parts.append(expr[last:].strip())
    return [p for p in parts if p]
