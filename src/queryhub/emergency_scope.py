"""What an emergency session covers (migration 240).

An allow list. A statement that is not on it waits for a super-admin, and so
does a statement that this module cannot read. The check reads the whole
request before it runs, so a request never stops in the middle.

In scope: rows, tables, indexes, views, sequences, schemas, types, grants on
objects, maintenance, and the cancel or end of a session.

Out of scope, with the reason:
- database users, passwords and role membership: they outlive the session,
- DROP DATABASE,
- replication slots, publications and subscriptions,
- DO, CALL, PREPARE, and a new function or trigger: nobody can read the body,
- extensions and ALTER SYSTEM,
- a copy of a masked column under another name (masked_copy.py): the copy would
  show the real values.
"""
from __future__ import annotations

import re

from . import ast_safety, masked_copy, query_safety

_PLAIN = frozenset({
    "SELECT", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN",
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "COMMENT",
    "VACUUM", "ANALYZE", "REINDEX", "CLUSTER", "REFRESH", "LOCK",
    "SAVEPOINT", "RELEASE", "ROLLBACK"})

_OBJECT = (r"(?:TABLE|(?:UNIQUE\s+)?INDEX|(?:RECURSIVE\s+)?VIEW|MATERIALIZED\s+VIEW"
           r"|SEQUENCE|SCHEMA|TYPE)\b")
_OBJECT_RE = {
    "CREATE": re.compile(
        r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:GLOBAL|LOCAL)\s+)?"
        r"(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?" + _OBJECT, re.IGNORECASE),
    "ALTER": re.compile(r"^ALTER\s+" + _OBJECT, re.IGNORECASE),
    "DROP": re.compile(r"^DROP\s+" + _OBJECT, re.IGNORECASE),
}
# CREATE SCHEMA can carry more statements, a trigger too.
_SCHEMA_RE = re.compile(r"^CREATE\s+SCHEMA\b", re.IGNORECASE)
_CARRIED_RE = re.compile(r"\b(?:CREATE|GRANT)\b", re.IGNORECASE)

# With no ON it is role membership.
_GRANT_RE = re.compile(
    r"^(?:GRANT|REVOKE)\b.*?\bON\s+(?!PARAMETER\b|FOREIGN\b|LANGUAGE\b|TABLESPACE\b)",
    re.IGNORECASE | re.DOTALL)

_SET_RE = re.compile(r"^SET\s+(?:(?:LOCAL|SESSION)\s+)?([A-Za-z_][\w.]*)", re.IGNORECASE)
_SET_EXTRA = frozenset({"role", "search_path", "maintenance_work_mem"})

_SESSION_FUNCS = frozenset({"pg_terminate_backend", "pg_cancel_backend"})

# Read in the raw text, so a quoted name counts too. A string literal with one
# of these words waits as well: that is a false refusal and not a gap.
_NAMES_RE = re.compile(
    r"\bcron\b|pg_authid|pg_shadow|pg_replication_|replication_slot|pg_logical_"
    r"|\bdblink|\bU&\"|pg_auth_members"
    # These run a text as SQL, and nobody reads that text.
    r"|query_to_xml|cursor_to_xml|table_to_xml|schema_to_xml|database_to_xml"
    r"|\bts_stat\b|\bts_rewrite\b|\bcrosstab|\bconnectby\b|\bxpath_table\b", re.IGNORECASE)

_CUT = 120


def _in_scope(raw: str, leading: str) -> bool:
    # This list builds on the function checks of ast_safety. With them off,
    # nothing is in scope.
    if not ast_safety.is_enabled():
        return False
    if _NAMES_RE.search(raw):
        return False
    if ast_safety.session_control_calls(raw) - _SESSION_FUNCS:
        return False
    code = " ".join(query_safety.code_text(raw).split())
    word = leading.upper()
    if word in _PLAIN:
        return True
    if word == "SET":
        m = _SET_RE.match(code)
        return m is not None and (m.group(1).lower() in _SET_EXTRA
                                  or m.group(1).lower() in query_safety.set_allowed())
    if word in ("GRANT", "REVOKE"):
        return bool(_GRANT_RE.match(code))
    shape = _OBJECT_RE.get(word)
    if shape is None or not shape.match(code):
        return False
    return not (_SCHEMA_RE.match(code) and _CARRIED_RE.search(code, 7))


def outside(report) -> str | None:
    """The first statement of a safety report that an emergency session does
    not cover, on one line and cut. None when it covers every statement."""
    for s in report.statements:
        if not _in_scope(s.raw, s.leading):
            return _line(s.raw)
    return None


def masked_copy_in(report, views: frozenset[str]) -> str | None:
    """The first statement that stores a masked column under another name."""
    for s in report.statements:
        if masked_copy.copies_masked(s.raw, s.leading, views):
            return _line(s.raw)
    return None


def _line(raw: str) -> str:
    line = " ".join(query_safety.mask_password_literals(raw).split())
    return line if len(line) <= _CUT else line[:_CUT] + "..."
