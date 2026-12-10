"""Standard database reports from the catalog snapshot (row 9.6).

What matters:

* the route needs the same grant as /schema and refuses an unknown report;
* the reports read the bot DB only, never the target;
* the shapes and the sort order: largest first, an unknown size last;
* the row cap, and the answer says when it cut the list;
* an engine with no sizes gets a note, and the index report always says that
  the snapshot has no index size.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub.web import catalog_reports as cr
from queryhub.web import routes_data as rd

CLAIMS = {"sub": "U0AB12CD34"}
TARGET = SimpleNamespace(id=7, alias="srv-alpha", host="db.example.internal",
                         port=5432, engine="postgres", enabled=True)
AT = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def rel(schema, name, kind="table", rows=None, size=None, parts=None, indexes=None):
    return {"schema_name": schema, "table_name": name, "relkind": kind,
            "row_estimate": rows, "total_bytes": size, "partition_count": parts,
            "indexes": indexes}


PG_RELATIONS = [
    rel("public", "orders", rows=1200, size=90_000, indexes=[
        {"name": "orders_pkey", "def": "CREATE UNIQUE INDEX orders_pkey ON public.orders USING btree (id)"},
        {"name": "orders_user_idx", "def": "CREATE INDEX orders_user_idx ON public.orders USING btree (user_id)"},
    ]),
    rel("public", "events", kind="partitioned", rows=50_000, size=4_000_000, parts=12, indexes=[
        {"name": "events_pkey", "def": "CREATE UNIQUE INDEX events_pkey ON ONLY public.events USING btree (id, at)"},
    ]),
    rel("public", "v_orders", kind="view"),
    rel("sales", "daily", kind="matview", rows=30, size=8_192),
    rel("sales", "staging", rows=None, size=None),
]


# ---- pure builders ---------------------------------------------------------------

def test_largest_tables_sorts_by_size_and_skips_views():
    rows = cr.largest_tables(PG_RELATIONS)
    assert [(r["schema"], r["name"]) for r in rows] == [
        ("public", "events"), ("public", "orders"), ("sales", "daily"), ("sales", "staging")]
    assert rows[0] == {"schema": "public", "name": "events", "kind": "partitioned",
                       "rows": 50_000, "bytes": 4_000_000, "indexes": 1, "partitions": 12}
    assert rows[-1]["bytes"] is None, "an unknown size goes last"


def test_largest_indexes_carries_definition_uniqueness_and_table_size():
    rows = cr.largest_indexes(PG_RELATIONS)
    assert [r["name"] for r in rows] == ["events_pkey", "orders_pkey", "orders_user_idx"]
    pk = rows[1]
    assert pk["table"] == "orders" and pk["schema"] == "public"
    assert pk["unique"] is True and pk["primary"] is True and pk["columns"] == ["id"]
    assert pk["tableBytes"] == 90_000
    assert pk["definition"].startswith("CREATE UNIQUE INDEX orders_pkey")
    assert rows[2]["unique"] is False and rows[2]["primary"] is False
    assert "bytes" not in pk, "the snapshot has no index size, so none is invented"


def test_largest_indexes_reads_the_sql_server_form():
    rows = cr.largest_indexes([rel("dbo", "Orders", rows=5, size=64, indexes=[
        {"name": "PK_Orders", "def": "(OrderId) UNIQUE PRIMARY KEY"},
        {"name": "IX_Orders_Cust", "def": "(CustomerId) INCLUDE (Total)"}])])
    assert [(r["name"], r["unique"], r["primary"], r["columns"]) for r in rows] == [
        ("IX_Orders_Cust", False, False, ["CustomerId"]),
        ("PK_Orders", True, True, ["OrderId"])]


def test_schema_summary_counts_objects_and_sums_sizes():
    rows = cr.schema_summary(PG_RELATIONS, [{"schema_name": "public", "n": 3},
                                            {"schema_name": "util", "n": 2}])
    by = {r["schema"]: r for r in rows}
    assert by["public"] == {"schema": "public", "tables": 2, "views": 1, "functions": 3,
                            "bytes": 4_090_000, "rows": 51_200}
    assert by["sales"] == {"schema": "sales", "tables": 1, "views": 1, "functions": 0,
                           "bytes": 8_192, "rows": 30}
    assert by["util"] == {"schema": "util", "tables": 0, "views": 0, "functions": 2,
                          "bytes": None, "rows": None}
    assert [r["schema"] for r in rows] == ["public", "sales", "util"]


def test_the_cap_cuts_the_list_and_says_so():
    many = [rel("s", f"t{i:04d}", rows=i, size=i) for i in range(cr.ROW_CAP + 100)]
    out = cr.build("largest-tables", many, [], engine="postgres", snapshot_at=AT)
    assert len(out["rows"]) == cr.ROW_CAP
    assert out["total"] == cr.ROW_CAP + 100 and out["truncated"] is True
    assert out["rows"][0]["name"] == f"t{cr.ROW_CAP + 99:04d}", "the largest stays in"
    small = cr.build("largest-tables", many[:3], [], engine="postgres", snapshot_at=AT)
    assert small["truncated"] is False and small["total"] == 3


def test_an_engine_without_sizes_gets_a_note():
    rels = [rel("default", "hits", rows=None, size=None,
                indexes=[{"name": "sorting key", "def": "ORDER BY (id)"}])]
    out = cr.build("largest-tables", rels, [], engine="clickhouse", snapshot_at=AT)
    assert out["sizes"] is False and cr.NOTE_NO_SIZES in out["notes"]
    idx = cr.build("largest-indexes", rels, [], engine="clickhouse", snapshot_at=AT)
    assert idx["notes"] == [cr.NOTE_NO_INDEX_SIZE, cr.NOTE_NO_SIZES]
    assert idx["rows"][0]["definition"] == "ORDER BY (id)"
    with_sizes = cr.build("largest-indexes", PG_RELATIONS, [], engine="postgres", snapshot_at=AT)
    assert with_sizes["sizes"] is True and with_sizes["notes"] == [cr.NOTE_NO_INDEX_SIZE]


def test_an_empty_catalog_has_no_rows_and_no_size_note():
    out = cr.build("schema-summary", [], [], engine="postgres", snapshot_at=None)
    assert out["rows"] == [] and out["total"] == 0 and out["notes"] == []
    assert out["snapshotAt"] is None


# ---- the route -------------------------------------------------------------------

@pytest.fixture
def web(monkeypatch):
    state = {"granted": TARGET, "sql": [], "relations": PG_RELATIONS}
    monkeypatch.setattr(rd.deps, "require_whitelisted", lambda claims: None)
    monkeypatch.setattr(rd, "_granted_db",
                        lambda uid, conn, dbname: (state["granted"], {"mode": "ro"})
                        if state["granted"] else (None, None))
    monkeypatch.setattr(rd.schema_catalog, "catalog_stamp",
                        lambda tid, dbname: {"snapshotAt": AT, "sig": "5:1"})

    def _fetch_all(sql, params=None):
        state["sql"].append((sql, params))
        if "schema_functions" in sql:
            return [{"schema_name": "public", "n": 4}]
        return state["relations"]
    monkeypatch.setattr(cr.db, "fetch_all", _fetch_all)

    def _no_target(*a, **k):
        raise AssertionError("a report never reaches the target")
    monkeypatch.setattr(rd.psycopg, "connect", _no_target)
    monkeypatch.setattr(rd, "_ro_login", _no_target)
    return state


def test_the_route_needs_the_schema_grant(web):
    web["granted"] = None
    with pytest.raises(HTTPException) as e:
        rd.db_report("srv-alpha", "shop", "largest-tables", CLAIMS)
    assert (e.value.status_code, e.value.detail["code"]) == (404, "not_found")
    assert web["sql"] == [], "no catalog read without the grant"


def test_an_unknown_report_is_refused(web):
    with pytest.raises(HTTPException) as e:
        rd.db_report("srv-alpha", "shop", "everything", CLAIMS)
    assert e.value.status_code == 404
    assert "largest-tables" in e.value.detail["message"]
    assert web["sql"] == []


@pytest.mark.parametrize("name", list(cr.REPORTS))
def test_each_report_answers_from_the_bot_db(web, name):
    out = rd.db_report("srv-alpha", "shop", name, CLAIMS)
    assert out["report"] == name and out["title"] == cr.REPORTS[name]
    assert out["snapshotAt"] == AT and out["engine"] == "postgres"
    assert out["rows"], name
    assert all(p == (7, "shop") for _sql, p in web["sql"])
    reads_functions = any("schema_functions" in s for s, _p in web["sql"])
    assert reads_functions is (name == "schema-summary")


def test_the_route_passes_the_engine_of_the_target(web, monkeypatch):
    web["granted"] = SimpleNamespace(**{**vars(TARGET), "engine": "mssql"})
    web["relations"] = [rel("dbo", "Orders", rows=3, size=None)]
    out = rd.db_report("srv-alpha", "shop", "largest-tables", CLAIMS)
    assert out["engine"] == "mssql" and out["sizes"] is False
    assert cr.NOTE_NO_SIZES in out["notes"]


def test_the_report_route_is_registered_under_api():
    paths = {getattr(r, "path", "") for r in rd.router.routes}
    assert "/api/connections/{conn}/databases/{dbname}/reports/{name}" in paths
