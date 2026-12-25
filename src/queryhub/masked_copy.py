"""Does a PostgreSQL statement store a masked column under another name?

A result is masked by the name of its columns, by the source columns of its own
SQL and by a scan of the values. A copy of `full_name` into a column `n` loses
the first two, and no scan knows a person's name. So a person who can copy such
a column can read it. An emergency session asks this module and sends such a
copy to a super-admin (emergency.py).

A copy that keeps the name stays masked, so it passes: `CREATE TABLE b AS SELECT
* FROM users`. What this module cannot read counts as a copy.
"""
from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp

from . import pii

log = logging.getLogger(__name__)

_LEADING = frozenset({"SELECT", "WITH", "CREATE", "INSERT", "UPDATE", "MERGE", "ALTER"})
_UNREAD_RE = re.compile(r"\b(?:AS|RENAME|USING|GENERATED|INTO)\b", re.IGNORECASE)


class _Copy(Exception):
    """Found one."""


def _name(node) -> str:
    return node.name if node is not None else ""


class _Reader:
    def __init__(self, tree: exp.Expr):
        self.tree = tree
        self.tables = {n.lower() for t in tree.find_all(exp.Table) for n in (t.name, t.alias) if n}
        self.tables |= {a.name.lower() for a in tree.find_all(exp.TableAlias) if a.name}
        # A list of new names (`t(a, b)`, a UNION, a view with a column list)
        # renames by position. Then no kept name proves anything.
        self.by_position = bool(list(tree.find_all(exp.SetOperation)))

    def masked(self, node) -> bool:
        """Whether an expression reads a masked column, or a whole row."""
        if node is None:
            return False
        for c in node.find_all(exp.Column):
            if isinstance(c.this, exp.Star) or (not c.table and c.name.lower() in self.tables):
                return True
        if any(not isinstance(s.parent, exp.Count) for s in node.find_all(exp.Star)):
            return True
        qualifiers = {id(q) for c in node.find_all(exp.Column)
                      for q in (c.args.get("table"), c.args.get("db"), c.args.get("catalog"))}
        names = [i.name for i in node.find_all(exp.Identifier) if id(i) not in qualifiers]
        return bool(names and pii.column_pii_map(names))

    def store(self, name: str, value) -> None:
        """`value` goes into the column `name`."""
        if self.masked(value) and (self.by_position or not pii.column_pii_map([name])):
            raise _Copy

    def selects(self, skip=None) -> None:
        for s in self.tree.find_all(exp.Select):
            if s is skip:
                continue
            for p in s.expressions:
                if isinstance(p, exp.Star) or (isinstance(p, exp.Column)
                                               and isinstance(p.this, exp.Star)):
                    if self.by_position:        # every name is kept, else
                        raise _Copy
                    continue
                self.store(p.alias_or_name, p.this if isinstance(p, exp.Alias) else p)

    def sets(self, pairs) -> None:
        for eq in pairs or []:
            if isinstance(eq, exp.EQ):
                self.store(_name(eq.this), eq.expression)
            elif self.masked(eq):
                raise _Copy

    def insert(self, node: exp.Expression) -> None:
        """INSERT, and the INSERT branch of a MERGE."""
        target = node.this
        columns = [c.name for c in target.expressions] if isinstance(
            target, (exp.Schema, exp.Tuple)) else []
        source = node.args.get("expression")
        if node.args.get("source") or isinstance(source, exp.Table):
            raise _Copy                          # INSERT INTO a TABLE b
        if isinstance(source, exp.Select):
            values = [source.expressions]
        elif isinstance(source, exp.Values):
            values = [t.expressions for t in source.expressions]
        elif isinstance(source, exp.Tuple):
            values = [source.expressions]
        elif source is None:
            values = []
        else:
            raise _Copy                          # a UNION, or a shape not known here
        for row in values:
            for i, v in enumerate(row):
                self.store(columns[i] if i < len(columns) else "",
                           v.this if isinstance(v, exp.Alias) else v)
        self.selects(skip=source)

    def read(self) -> None:
        tree = self.tree
        if any(a.columns for a in tree.find_all(exp.TableAlias)):
            raise _Copy
        for c in tree.find_all(exp.ComputedColumnConstraint):
            if self.masked(c.this):
                raise _Copy
        if isinstance(tree, exp.Alter):
            self.alter(tree)
        elif isinstance(tree, exp.Create):
            source = tree.args.get("expression")
            if source is None:
                return
            if isinstance(tree.this, exp.Schema) and tree.this.expressions:
                self.by_position = True
            if not isinstance(source, exp.Query):
                raise _Copy
            self.selects()
        elif isinstance(tree, exp.Insert):
            self.insert(tree)
            conflict = tree.args.get("conflict")
            self.sets(conflict.expressions if conflict else None)
        elif isinstance(tree, exp.Update):
            self.sets(tree.expressions)
            self.selects()
        elif isinstance(tree, exp.Merge):
            for when in tree.find_all(exp.When):
                then = when.args.get("then")
                if isinstance(then, exp.Update):
                    self.sets(then.expressions)
                elif isinstance(then, exp.Insert):
                    self.insert(then)
            self.selects()
        elif isinstance(tree, exp.Query):
            if tree.find(exp.Into):
                self.selects()
        else:
            raise _Copy

    def alter(self, tree: exp.Alter) -> None:
        for a in tree.args.get("actions") or []:
            if isinstance(a, exp.RenameColumn):
                self.store(_name(a.args.get("to")), a.this)
            elif isinstance(a, exp.AlterRename) and pii.column_pii_map(
                    [i.name for i in a.find_all(exp.Identifier)]):
                raise _Copy                      # RENAME full_name TO n, with no COLUMN
            elif isinstance(a, exp.AlterColumn):
                self.store(_name(a.this), a.args.get("using"))


def copies_masked(sql: str, leading: str, views: frozenset[str] = frozenset()) -> bool:
    """`views` holds the lower-case names of the views of the database. The
    column names of a view can hide a masked column, so a copy out of one
    counts as a copy of it."""
    if leading.upper() not in _LEADING or not pii.is_enabled():
        return False
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
        if isinstance(tree, exp.Command):
            return bool(_UNREAD_RE.search(sql))
        reader = _Reader(tree)
        reader.read()
        if isinstance(tree, exp.Alter) or (isinstance(tree, exp.Query)
                                           and not tree.find(exp.Into)):
            return False
        target = tree.this if not isinstance(tree, exp.Query) else None
        return any(t.name.lower() in views for t in tree.find_all(exp.Table)
                   if target is None or t is not (target.this if isinstance(target, exp.Schema)
                                                  else target))
    except _Copy:
        return True
    except Exception:
        log.warning("masked_copy could not read a statement", exc_info=True)
        return True
