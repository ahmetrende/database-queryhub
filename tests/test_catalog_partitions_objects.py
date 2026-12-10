"""Partitions, sequences, triggers and types in the catalog (migration 232).

What matters:

* each engine names its own scans, and an engine without one has None;
* the scans read without side effects (no nextval) and fetch one row over the
  cap, so the snapshot can cut the list and say so;
* a failed scan keeps the stored rows, an empty scan clears them;
* the sync is a diff, like the routines sync;
* partition children never reach schema_tables;
* GET .../objects needs the /schema grant and reads the bot DB only.
"""
from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import engines
from queryhub import schema_catalog as sc
from queryhub.web import routes_data as rd


class RecordingCursor:
    def __init__(self):
        self.sql: list[str] = []
        self.params: list = []

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        self.params.append(params)


# ---- the spec SQL, per engine ------------------------------------------------

def test_postgres_scans_read_the_catalog_without_side_effects():
    pg = engines.POSTGRES
    assert "pg_get_expr(c.relpartbound, c.oid)" in pg.partitions_sql
    assert "c.relispartition" in pg.partitions_sql
    assert f"LIMIT {engines.CATALOG_PARTITIONS_CAP + 1}" in pg.partitions_sql
    assert "pg_sequences" in pg.sequences_sql
    assert "nextval" not in pg.sequences_sql.lower(), "a scan must never move a sequence"
    assert "last_value" not in pg.sequences_sql, \
        "the current value changes all the time and would rewrite the row each hour"
    assert "NOT t.tgisinternal" in pg.triggers_sql
    assert "t.typtype IN ('e', 'd', 'c', 'r')" in pg.types_sql
    assert "deptype = 'e'" in pg.types_sql, "extension types stay out"
    for sql in (pg.sequences_sql, pg.triggers_sql, pg.types_sql):
        assert f"LIMIT {engines.CATALOG_OBJECTS_CAP + 1}" in sql
        assert "pg_catalog" in sql, "system schemas are filtered"


def test_sql_server_scans_use_its_own_catalog():
    ms = engines.MSSQL
    assert "sys.partition_range_values" in ms.partitions_sql
    assert f"TOP {engines.CATALOG_PARTITIONS_CAP + 1}" in ms.partitions_sql
    assert "sys.sequences" in ms.sequences_sql
    assert "current_value" not in ms.sequences_sql, "no current value, as on PostgreSQL"
    assert "parent_class = 0" in ms.triggers_sql, "database-level triggers are read"
    assert "is_user_defined = 1" in ms.types_sql
    for sql in (ms.sequences_sql, ms.triggers_sql, ms.types_sql):
        assert f"TOP {engines.CATALOG_OBJECTS_CAP + 1}" in sql
        assert "LIMIT" not in sql, "T-SQL has no LIMIT"


@pytest.mark.parametrize("spec", [engines.CLICKHOUSE, engines.ATHENA])
def test_an_engine_without_scans_has_none(spec):
    assert (spec.partitions_sql, spec.sequences_sql, spec.triggers_sql,
            spec.types_sql) == (None, None, None, None)


def test_partition_children_stay_out_of_the_table_list():
    assert "AND NOT c.relispartition" in sc._TABLES_SQL
    assert "AND NOT c.relispartition" in sc._COLUMNS_SQL


# ---- the scans ---------------------------------------------------------------

class _Desc:
    def __init__(self, name):
        self.name = name


class _PgCur:
    def __init__(self, conn):
        self.conn = conn
        self.rows, self.description = [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        name = next(k for k, s in self.conn.by_sql.items() if s == sql)
        if name in self.conn.fail:
            raise RuntimeError("boom")
        rows = self.conn.answers.get(name, [])
        cols = list(rows[0]) if rows else ["x"]
        self.description = [_Desc(c) for c in cols]
        self.rows = [tuple(r[c] for c in cols) for r in rows]

    def fetchall(self):
        return self.rows


class _PgConn:
    def __init__(self, answers, fail=()):
        self.answers, self.fail = answers, set(fail)
        self.rollbacks = 0
        spec = engines.POSTGRES
        self.by_sql = {"partitions": spec.partitions_sql, "sequences": spec.sequences_sql,
                       "triggers": spec.triggers_sql, "types": spec.types_sql}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return _PgCur(self)

    def rollback(self):
        self.rollbacks += 1


PG_TARGET = SimpleNamespace(id=7, alias="srv-alpha", engine="postgres",
                            host="db.example.internal", port=5432, username="ro")


def _seq(i):
    return {"schema_name": "public", "object_name": f"s{i:05d}", "data_type": "bigint",
            "start_value": "1", "increment_by": "1", "min_value": "1",
            "max_value": "9", "cycle": False}


def test_a_sequence_detail_has_the_definition_only():
    cur = RecordingCursor()
    sc._sync_objects(cur, 7, "app", "sequences", [{**_seq(1), "last_value": "42"}])
    import json
    detail = json.loads(cur.params[0][-1][0])
    assert detail == {"type": "bigint", "start": "1", "inc": "1", "min": "1",
                      "max": "9", "cycle": False}


def test_a_list_over_the_cap_is_cut_to_the_cap(monkeypatch):
    many = [_seq(i) for i in range(engines.CATALOG_OBJECTS_CAP + 1)]
    monkeypatch.setattr(sc, "_connect", lambda *a: _PgConn({"sequences": many}))
    out = sc._object_scans(PG_TARGET, "pw", "app")
    assert len(out["sequences"]) == engines.CATALOG_OBJECTS_CAP
    assert out["sequences"][-1]["object_name"] == f"s{engines.CATALOG_OBJECTS_CAP - 1:05d}"
    assert out["triggers"] == [] and out["partitions"] == []


def test_one_failed_scan_is_none_and_the_others_still_answer(monkeypatch):
    conn = _PgConn({"sequences": [_seq(1)]}, fail={"triggers"})
    monkeypatch.setattr(sc, "_connect", lambda *a: conn)
    out = sc._object_scans(PG_TARGET, "pw", "app")
    assert out["triggers"] is None
    assert [r["object_name"] for r in out["sequences"]] == ["s00001"]
    assert conn.rollbacks == 1, "the failed statement's transaction is rolled back"


def test_no_connection_means_every_scan_failed(monkeypatch):
    def boom(*a):
        raise OSError("unreachable")
    monkeypatch.setattr(sc, "_connect", boom)
    out = sc._object_scans(PG_TARGET, "pw", "app")
    assert out == {"partitions": None, "sequences": None, "triggers": None, "types": None}


def test_an_engine_without_scans_connects_nowhere(monkeypatch):
    monkeypatch.setattr(sc, "_connect", lambda *a: pytest.fail("no connection"))
    out = sc._object_scans(SimpleNamespace(**{**vars(PG_TARGET), "engine": "clickhouse"}),
                           "pw", "app")
    assert out == {"partitions": [], "sequences": [], "triggers": [], "types": []}


def test_sql_server_runs_its_scans_on_one_connection(monkeypatch):
    from queryhub import mssql_exec
    seen = {}

    def many(host, port, database, user, password, queries):
        seen["names"] = sorted(queries)
        return {k: [] for k in queries}
    monkeypatch.setattr(mssql_exec, "catalog_rows_many", many)
    sc._object_scans(SimpleNamespace(**{**vars(PG_TARGET), "engine": "mssql"}), "pw", "app")
    assert seen["names"] == ["partitions", "sequences", "triggers", "types"]


# ---- the sync ----------------------------------------------------------------

def test_a_failed_scan_keeps_the_stored_rows():
    cur = RecordingCursor()
    sc._sync_objects(cur, 7, "app", "triggers", None)
    sc._sync_partitions(cur, 7, "app", None)
    assert cur.sql == []


def test_an_empty_scan_clears_only_its_own_kind():
    cur = RecordingCursor()
    sc._sync_objects(cur, 7, "app", "types", [])
    assert cur.sql == ["DELETE FROM schema_objects WHERE target_server_id = %s "
                       "AND database_name = %s AND object_kind = %s"]
    assert cur.params == [(7, "app", "type")]


def test_triggers_upsert_as_a_diff_keyed_by_table():
    cur = RecordingCursor()
    rows = [{"schema_name": "public", "object_name": "trg_a", "parent_name": "orders",
             "timing": "BEFORE", "events": "INSERT", "enabled": True, "level": "row",
             "function_name": "audit.f"},
            {"schema_name": "public", "object_name": "trg_a", "parent_name": "items",
             "timing": "AFTER", "events": "DELETE", "enabled": False, "level": "statement",
             "function_name": None}]
    sc._sync_objects(cur, 7, "app", "triggers", rows)
    insert, delete = cur.sql
    assert insert.startswith("INSERT INTO schema_objects")
    assert "IS DISTINCT FROM EXCLUDED.detail" in insert
    _t, _d, kind, schemas, names, parents, details = cur.params[0]
    assert kind == "trigger" and parents == ["orders", "items"], \
        "one trigger name on two tables is two rows"
    assert '"enabled": false' in details[1] and '"timing": "AFTER"' in details[1]
    assert delete.startswith("DELETE FROM schema_objects so") and "NOT EXISTS" in delete


def test_a_long_type_summary_is_cut():
    cur = RecordingCursor()
    sc._sync_objects(cur, 7, "app", "types", [
        {"schema_name": "public", "object_name": "big", "type_kind": "enum",
         "summary": "x" * 900}])
    import json
    detail = json.loads(cur.params[0][-1][0])
    assert detail["kind"] == "enum"
    assert len(detail["summary"]) == sc._SUMMARY_MAX_CHARS
    assert detail["summary"].endswith("…")


def test_partitions_upsert_keeps_the_nested_parent():
    cur = RecordingCursor()
    sc._sync_partitions(cur, 7, "app", [
        {"parent_schema": "public", "parent_name": "events", "schema_name": "public",
         "partition_name": "events_2026", "partition_number": None,
         "bound": "FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')",
         "row_estimate": 10, "total_bytes": 8192, "is_partitioned": True},
        {"parent_schema": "public", "parent_name": "events_2026", "schema_name": "public",
         "partition_name": "events_2026_h1", "partition_number": None, "bound": "x",
         "row_estimate": 4, "total_bytes": 4096, "is_partitioned": False}])
    insert = cur.sql[0]
    assert insert.startswith("INSERT INTO schema_partitions") and "IS DISTINCT FROM" in insert
    p = cur.params[0]
    assert p[3] == ["events", "events_2026"], "the nested child names its own parent"
    assert p[10] == [True, False]


def test_the_snapshot_keeps_children_out_of_schema_tables(monkeypatch):
    """The partitions go to schema_partitions only. schema_tables gets the
    parent, as before."""
    parent = {"schema_name": "public", "table_name": "events", "relkind": "p",
              "row_estimate": 14, "total_bytes": 12288, "partition_count": 1,
              "partition_key": "RANGE (at)", "indexes": None, "foreign_keys": None,
              "comment": None}
    child = {"parent_schema": "public", "parent_name": "events", "schema_name": "public",
             "partition_name": "events_2026", "partition_number": None, "bound": "b",
             "row_estimate": 14, "total_bytes": 12288, "is_partitioned": False}

    class Conn(_PgConn):
        def cursor(self):
            outer = self

            class C(_PgCur):
                def execute(self, sql):
                    if sql in (sc._TABLES_SQL, sc._COLUMNS_SQL):
                        rows = [parent] if sql == sc._TABLES_SQL else []
                        cols = list(rows[0]) if rows else ["x"]
                        self.description = [_Desc(c) for c in cols]
                        self.rows = [tuple(r[c] for c in cols) for r in rows]
                        return
                    super().execute(sql)
            return C(outer)

    monkeypatch.setattr(sc, "_connect", lambda *a: Conn({"partitions": [child]}))
    monkeypatch.setattr(sc, "_routines", lambda *a, **k: [])
    seen = {}
    monkeypatch.setattr(sc, "_sync_tables",
                        lambda cur, tid, dbn, tables: seen.setdefault("tables", tables) and {})
    monkeypatch.setattr(sc, "_sync_columns", lambda *a: None)
    monkeypatch.setattr(sc, "_sync_routines", lambda *a: None)
    monkeypatch.setattr(sc, "_sync_partitions",
                        lambda cur, tid, dbn, rows: seen.setdefault("parts", rows))
    monkeypatch.setattr(sc, "_sync_objects", lambda *a: None)

    @contextlib.contextmanager
    def tx():
        yield RecordingCursor()
    monkeypatch.setattr(sc.db, "transaction", tx)
    sc.snapshot_database(PG_TARGET, "pw", "app")
    assert [t["table_name"] for t in seen["tables"]] == ["events"]
    assert [p["partition_name"] for p in seen["parts"]] == ["events_2026"]


# ---- the read side and the route ---------------------------------------------

def test_catalog_objects_caps_each_list_and_says_so(monkeypatch):
    objs = [{"object_kind": "sequence", "schema_name": "public", "object_name": f"s{i}",
             "parent_name": "", "detail": {"type": "bigint"}} for i in range(5)]
    objs.append({"object_kind": "trigger", "schema_name": "public", "object_name": "t",
                 "parent_name": "orders", "detail": '{"timing": "AFTER"}'})
    parts = [{"parent_schema": "public", "parent_name": "events", "schema_name": "public",
              "partition_name": f"p{i}", "partition_number": None, "bound": None,
              "row_estimate": 1, "total_bytes": 2, "is_partitioned": False} for i in range(4)]
    monkeypatch.setattr(sc.db, "fetch_all",
                        lambda sql, p=None: parts if "schema_partitions" in sql else objs)
    out = sc.catalog_objects(7, "app", cap=3, partition_cap=3)
    assert [s["n"] for s in out["sequences"]] == ["s0", "s1", "s2"]
    assert out["truncated"] == {"sequences": True, "partitions": True}
    assert out["triggers"] == [{"s": "public", "n": "t", "timing": "AFTER", "table": "orders"}]
    assert [p["n"] for p in out["partitions"]] == ["p0", "p1", "p2"]
    assert out["partitions"][0]["pt"] == "events"


@pytest.fixture
def web(monkeypatch):
    state = {"granted": SimpleNamespace(id=7, engine="postgres"), "reads": []}
    monkeypatch.setattr(rd.deps, "require_whitelisted", lambda claims: None)
    monkeypatch.setattr(rd, "_granted_db",
                        lambda uid, conn, dbname: (state["granted"], {"mode": "ro"})
                        if state["granted"] else (None, None))

    def objects(tid, dbname, cap, partition_cap):
        state["reads"].append((tid, dbname, cap, partition_cap))
        return {"sequences": [], "triggers": [], "types": [], "partitions": [], "truncated": {}}
    monkeypatch.setattr(rd.schema_catalog, "catalog_objects", objects)
    monkeypatch.setattr(rd.psycopg, "connect", lambda *a, **k: pytest.fail("never the target"))
    return state


def test_the_objects_route_needs_the_schema_grant(web):
    web["granted"] = None
    with pytest.raises(HTTPException) as e:
        rd.db_objects("srv-alpha", "app", {"sub": "U0AB12CD34"})
    assert (e.value.status_code, e.value.detail["code"]) == (404, "not_found")
    assert web["reads"] == [], "no catalog read without the grant"


def test_the_objects_route_says_what_the_engine_scans(web):
    out = rd.db_objects("srv-alpha", "app", {"sub": "U0AB12CD34"})
    assert out["supported"] == {"partitions": True, "sequences": True,
                                "triggers": True, "types": True}
    assert web["reads"] == [(7, "app", rd.OBJECTS_CAP, rd.PARTITIONS_CAP)]
    web["granted"] = SimpleNamespace(id=9, engine="clickhouse")
    out = rd.db_objects("srv-click", "events", {"sub": "U0AB12CD34"})
    assert set(out["supported"].values()) == {False}


def test_the_objects_route_is_registered_under_api():
    paths = {getattr(r, "path", "") for r in rd.router.routes}
    assert "/api/connections/{conn}/databases/{dbname}/objects" in paths


def test_schema_sends_the_partition_count_only_for_a_partitioned_table(monkeypatch):
    monkeypatch.setattr(rd.deps, "require_whitelisted", lambda claims: None)
    monkeypatch.setattr(rd, "_granted_db",
                        lambda uid, alias, dbname: (SimpleNamespace(id=7, engine="postgres"), {}))
    monkeypatch.setattr(rd.schema_catalog, "catalog_stamp",
                        lambda tid, dbn: {"snapshotAt": None, "sig": "s"})
    trows = [
        {"id": 1, "schema_name": "public", "table_name": "events", "relkind": "partitioned",
         "row_estimate": 9, "indexes": None, "foreign_keys": None, "comment": None,
         "partition_count": 12, "partition_key": "RANGE (at)"},
        {"id": 2, "schema_name": "public", "table_name": "orders", "relkind": "table",
         "row_estimate": 3, "indexes": None, "foreign_keys": None, "comment": None,
         "partition_count": None, "partition_key": None},
    ]
    monkeypatch.setattr(rd.db, "fetch_all",
                        lambda sql, p=None: trows if "FROM schema_tables WHERE" in sql else [])
    from queryhub import pii
    monkeypatch.setattr(pii, "column_pii_map", lambda names: [])
    out = rd.db_schema("srv-alpha", "app", claims={"sub": "U0AB12CD34"})
    by = {t["name"]: t for t in out["tables"]}
    assert (by["events"]["partitionCount"], by["events"]["partitionKey"]) == (12, "RANGE (at)")
    assert "partitionCount" not in by["orders"] and "partitionKey" not in by["orders"]
