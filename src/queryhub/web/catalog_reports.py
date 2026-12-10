"""Standard database reports, built from the hourly catalog snapshot.

SSMS has "Standard Reports" and DBeaver has dashboards. These reports give the
same first answers: which tables are the largest, which indexes exist, and
how big each schema is.

The reports read `schema_tables` and `schema_functions` in the bot DB only.
They never connect to the target. A caller who can open the database in the
tree (GET .../schema) can read its reports, and nobody else can. The route in
routes_data.py applies that check before it calls `load`.

What the snapshot holds per engine:

* PostgreSQL: rows and total size (heap + indexes + TOAST) for tables,
  partitioned tables and materialized views. Views have no size.
* SQL Server: rows and used size per table.
* ClickHouse: rows and bytes per table. The sorting key is the only "index".
* Athena: rows and size when the Glue table records them.

No engine stores the size of one index. The index report says so and sorts
the indexes by the size of their table.
"""
from __future__ import annotations

from typing import Any

from .. import db
from . import mapping

REPORTS: dict[str, str] = {
    "largest-tables": "Largest tables",
    "largest-indexes": "Indexes by table size",
    "schema-summary": "Schema summary",
}

#: The most rows one report returns. The answer says when it cut the list.
ROW_CAP = 500

# Relations that hold rows. A view holds none, so it has no size and no row
# estimate, and it is not a "largest table".
_TABLE_KINDS = ("table", "partitioned", "matview", "foreign")

NOTE_NO_INDEX_SIZE = ("The snapshot does not hold the size of an index. "
                      "The list shows each index with the size of its table, "
                      "largest table first.")
NOTE_NO_SIZES = ("The snapshot has no sizes for this database. "
                 "The engine does not report them, so the size columns are empty.")

_RELATIONS_SQL = (
    "SELECT schema_name, table_name, relkind, row_estimate, total_bytes, "
    "       partition_count, indexes "
    "FROM schema_tables WHERE target_server_id = %s AND database_name = %s "
    "ORDER BY schema_name, table_name")

_FUNCTIONS_SQL = (
    "SELECT schema_name, count(*) AS n FROM schema_functions "
    "WHERE target_server_id = %s AND database_name = %s "
    "GROUP BY schema_name ORDER BY schema_name")


def _desc(v) -> tuple:
    """Sort key: the largest number first, an unknown value last."""
    return (v is None, -(v or 0))


def _int(v):
    return None if v is None else int(v)


def largest_tables(relations: list[dict]) -> list[dict]:
    """Tables by total size, then by rows. Pure."""
    out = [{
        "schema": r["schema_name"],
        "name": r["table_name"],
        "kind": r["relkind"],
        "rows": _int(r.get("row_estimate")),
        "bytes": _int(r.get("total_bytes")),
        "indexes": len(r.get("indexes") or []),
        "partitions": _int(r.get("partition_count")),
    } for r in relations if r["relkind"] in _TABLE_KINDS]
    out.sort(key=lambda x: (_desc(x["bytes"]), _desc(x["rows"]), x["schema"], x["name"]))
    return out


def largest_indexes(relations: list[dict]) -> list[dict]:
    """Every index with its definition, the largest table first. Pure.

    The snapshot has no size for one index, so `tableBytes` is the size of the
    table that owns it."""
    out = []
    for r in relations:
        if r["relkind"] not in _TABLE_KINDS:
            continue
        for ix in r.get("indexes") or []:
            p = mapping.parse_index(ix)
            out.append({
                "schema": r["schema_name"],
                "table": r["table_name"],
                "name": ix.get("name") or "",
                "definition": (ix.get("def") or "").strip() or None,
                "unique": bool(p["unique"]),
                "primary": bool(p["pk"]),
                "columns": p["cols"],
                "tableBytes": _int(r.get("total_bytes")),
            })
    out.sort(key=lambda x: (_desc(x["tableBytes"]), x["schema"], x["table"], x["name"]))
    return out


def schema_summary(relations: list[dict], functions: list[dict]) -> list[dict]:
    """One row per schema: object counts, total size and rows. Pure.

    A schema that holds only functions is listed too. `bytes` and `rows` stay
    None when no relation of the schema has a value."""
    by: dict[str, dict[str, Any]] = {}

    def row(schema: str) -> dict:
        return by.setdefault(schema, {"schema": schema, "tables": 0, "views": 0,
                                      "functions": 0, "bytes": None, "rows": None})

    for r in relations:
        s = row(r["schema_name"])
        if r["relkind"] in ("view", "matview"):
            s["views"] += 1
        else:
            s["tables"] += 1
        if r.get("total_bytes") is not None:
            s["bytes"] = (s["bytes"] or 0) + int(r["total_bytes"])
        if r["relkind"] != "view" and r.get("row_estimate") is not None:
            s["rows"] = (s["rows"] or 0) + int(r["row_estimate"])
    for f in functions:
        row(f["schema_name"])["functions"] += int(f["n"] or 0)
    out = list(by.values())
    out.sort(key=lambda x: (_desc(x["bytes"]), _desc(x["rows"]), x["schema"]))
    return out


def has_sizes(relations: list[dict]) -> bool:
    """True when the snapshot holds a size for at least one relation."""
    return any(r.get("total_bytes") is not None
               for r in relations if r["relkind"] != "view")


def build(name: str, relations: list[dict], functions: list[dict], *,
          engine: str, snapshot_at, cap: int = ROW_CAP) -> dict:
    """The answer of one report. Pure. `name` must be a key of REPORTS."""
    if name == "largest-tables":
        rows = largest_tables(relations)
    elif name == "largest-indexes":
        rows = largest_indexes(relations)
    elif name == "schema-summary":
        rows = schema_summary(relations, functions)
    else:
        raise KeyError(name)
    sizes = has_sizes(relations)
    notes = []
    if name == "largest-indexes":
        notes.append(NOTE_NO_INDEX_SIZE)
    if relations and not sizes:
        notes.append(NOTE_NO_SIZES)
    total = len(rows)
    return {
        "report": name,
        "title": REPORTS[name],
        "engine": engine,
        "snapshotAt": snapshot_at,
        "sizes": sizes,
        "total": total,
        "truncated": total > cap,
        "rows": rows[:cap],
        "notes": notes,
    }


def load(target_id: int, database: str, name: str, *, engine: str,
         snapshot_at) -> dict:
    """Read the snapshot of one database from the bot DB and build a report.
    One or two queries on the bot DB. It never reaches the target."""
    relations = db.fetch_all(_RELATIONS_SQL, (target_id, database))
    functions = (db.fetch_all(_FUNCTIONS_SQL, (target_id, database))
                 if name == "schema-summary" else [])
    return build(name, relations, functions, engine=engine, snapshot_at=snapshot_at)
