"""Combined results of a bundle: one table, one file, or one file per database.

A run on several databases returns one table per database. The "All results"
view shows them as one table whose first columns are the server and the
database. The same table downloads as one file, or as a ZIP with one file per
database. Every byte comes from each item's stored, already masked CSV. Only
the submitter reads a bundle.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import zipfile

import pytest
from fastapi import HTTPException

from queryhub import result_export
from queryhub.web import routes_queries as rq

OWNER = "U0EXAMPLE001"
OTHER = "U0EXAMPLE002"
CLAIMS = {"sub": OWNER, "name": "Example"}


def _body(resp) -> bytes:
    if hasattr(resp, "body_iterator"):
        async def collect():
            return b"".join([c async for c in resp.body_iterator])
        return asyncio.run(collect())
    with open(resp.path, "rb") as fh:
        return fh.read()


def _req(i, status, *, tid, db, path=None, rows=None):
    return {"id": i, "position": i, "target_server_id": tid, "database_name": db,
            "status": status, "csv_file_path": path, "row_count": rows}


@pytest.fixture
def world(tmp_path, monkeypatch):
    # srv-a has id, name. Its sidecar says row 2's name is a real NULL.
    a = tmp_path / "req_11_20261205T100000Z.csv"
    a.write_text("id,name\n1,***MASKED***\n2,\n", encoding="utf-8")
    (tmp_path / (a.name + ".nulls")).write_text("v1 2\n1 1\n", encoding="ascii")
    # srv-b has id, name, region: one more column.
    b = tmp_path / "req_12_20261205T100000Z.csv"
    b.write_text("id,name,region\n3,x\ty,eu\n", encoding="utf-8")
    st = {"bundle": {"id": 7, "kind": "fleet"}, "audit": [], "cap": 100000, "rows": [
        _req(11, "completed", tid=101, db="orders", path=str(a), rows=2),
        _req(12, "completed", tid=102, db="orders", path=str(b), rows=1),
        _req(13, "failed", tid=103, db="orders"),
        _req(14, "completed", tid=104, db="orders"),                      # a write
        _req(15, "completed", tid=105, db="orders", path=str(tmp_path / "gone.csv"), rows=1),
    ]}

    def fetch_one(sql, params=None):
        assert "FROM request_bundles" in sql
        return st["bundle"] if params == (7, OWNER) else None

    def fetch_all(sql, params=None):
        assert "FROM requests" in sql and params == (7, OWNER)
        return st["rows"]

    monkeypatch.setattr(rq.deps, "require_whitelisted", lambda claims: None)
    monkeypatch.setattr(rq.db, "fetch_one", fetch_one)
    monkeypatch.setattr(rq.db, "fetch_all", fetch_all)
    monkeypatch.setattr(rq, "_alias_of", lambda tid: {101: "srv-a", 102: "srv-b", 103: "srv-c",
                                                      104: "srv-d", 105: "srv/e"}[tid])
    monkeypatch.setattr(rq.audit_mod, "log", lambda *a, **k: st["audit"].append(a))
    monkeypatch.setattr(rq.cfg, "get_int",
                        lambda key, default: st["cap"] if key == "result_export_max_rows" else default)
    return st


# ---- the helpers -------------------------------------------------------------

def test_union_keeps_first_seen_order():
    assert result_export.union_columns([["id", "name"], ["id", "region", "name"], []]) == [
        "id", "name", "region"]


def test_tsv_quotes_a_tab_and_writes_none_empty():
    out = b"".join(result_export.stream_tsv(["a", "b"], [["x\ty", None], ["1", "2"]]))
    assert out.decode() == 'a\tb\r\n"x\ty"\t\r\n1\t2\r\n'


def test_csv_with_bom_starts_with_the_mark():
    out = b"".join(result_export.stream_delimited(["a"], [["é"]], bom=True))
    assert out.startswith(b"\xef\xbb\xbf") and out[3:].decode() == "a\r\né\r\n"


# ---- the grid ----------------------------------------------------------------

def test_someone_else_gets_404(world):
    with pytest.raises(HTTPException) as e:
        rq.bundle_results(7, claims={"sub": OTHER})
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        rq.bundle_results_file(7, "csv", claims={"sub": OTHER})
    assert e.value.status_code == 404
    assert world["audit"] == []


def test_grid_has_server_and_database_first_and_the_union_of_columns(world):
    r = rq.bundle_results(7, claims=CLAIMS)
    assert r["cols"] == ["server", "database", "id", "name", "region"]
    assert r["rows"] == [
        {"server": "srv-a", "database": "orders", "id": "1", "name": "***MASKED***", "region": None},
        # The sidecar says this name is a real NULL.
        {"server": "srv-a", "database": "orders", "id": "2", "name": None, "region": None},
        {"server": "srv-b", "database": "orders", "id": "3", "name": "x\ty", "region": "eu"},
    ]
    assert r["total"] == 3
    assert r["differentColumns"] == 1
    assert [i["server"] for i in r["items"]] == ["srv-a", "srv-b"]
    # A failed item is in neither list. A write and an expired file are left out.
    assert r["leftOut"] == [
        {"queryId": "14", "server": "srv-d", "database": "orders", "reason": "no_table"},
        {"queryId": "15", "server": "srv/e", "database": "orders", "reason": "expired"},
    ]
    # Viewing the grid is not a download.
    assert world["audit"] == []


def test_grid_pages_across_databases(world):
    r = rq.bundle_results(7, offset=1, limit=1, claims=CLAIMS)
    assert [(x["server"], x["id"]) for x in r["rows"]] == [("srv-a", "2")]
    r = rq.bundle_results(7, offset=2, limit=5, claims=CLAIMS)
    assert [(x["server"], x["id"]) for x in r["rows"]] == [("srv-b", "3")]


def test_a_result_column_named_server_keeps_its_own_name(world, tmp_path):
    c = tmp_path / "req_16.csv"
    c.write_text("server\nown\n", encoding="utf-8")
    world["rows"] = [_req(16, "completed", tid=101, db="orders", path=str(c), rows=1)]
    r = rq.bundle_results(7, claims=CLAIMS)
    assert r["cols"] == ["server", "database", "server (2)"]
    assert r["rows"] == [{"server": "srv-a", "database": "orders", "server (2)": "own"}]


# ---- one combined file -----------------------------------------------------------

def test_combined_csv_and_audit_per_item(world):
    resp = rq.bundle_results_file(7, "csv", claims=CLAIMS)
    assert resp.headers["content-disposition"] == 'attachment; filename="queryhub_bundle_7.csv"'
    rows = list(csv.reader(io.StringIO(_body(resp).decode())))
    assert rows == [["server", "database", "id", "name", "region"],
                    ["srv-a", "orders", "1", "***MASKED***", ""],
                    ["srv-a", "orders", "2", "", ""],
                    ["srv-b", "orders", "3", "x\ty", "eu"]]
    assert [(a[0], a[3], a[4]["format"], a[4]["bundle"], a[4]["shape"]) for a in world["audit"]] == [
        (11, "web_result_downloaded", "csv", 7, "combined"),
        (12, "web_result_downloaded", "csv", 7, "combined")]


def test_combined_csv_for_excel_has_a_bom(world):
    resp = rq.bundle_results_file(7, "csv", fmt_q="csv-bom", claims=CLAIMS)
    assert _body(resp).startswith(b"\xef\xbb\xbfserver,database")
    assert world["audit"][0][4]["format"] == "csv-bom"


def test_combined_tsv(world):
    out = _body(rq.bundle_results_file(7, "tsv", claims=CLAIMS)).decode()
    assert out.splitlines()[0] == "server\tdatabase\tid\tname\tregion"
    assert '"x\ty"' in out


def test_combined_json_keeps_null_apart_from_a_value(world):
    doc = json.loads(_body(rq.bundle_results_file(7, "json", claims=CLAIMS)))
    assert doc["columns"] == ["server", "database", "id", "name", "region"]
    assert doc["rows"][1] == {"server": "srv-a", "database": "orders", "id": "2",
                              "name": None, "region": None}
    assert doc["rows"][2]["region"] == "eu"


def test_combined_sql_writes_null_for_a_missing_column(world):
    out = _body(rq.bundle_results_file(7, "sql", claims=CLAIMS)).decode()
    assert ("INSERT INTO \"table_name\" (\"server\", \"database\", \"id\", \"name\", \"region\") "
            "VALUES ('srv-a', 'orders', '1', '***MASKED***', NULL);") in out


def test_combined_markdown_and_xlsx(world):
    md = _body(rq.bundle_results_file(7, "md", claims=CLAIMS)).decode()
    assert md.splitlines()[0] == "| server | database | id | name | region |"
    resp = rq.bundle_results_file(7, "xlsx", claims=CLAIMS)
    from openpyxl import load_workbook
    wb = load_workbook(resp.path, read_only=True)
    got = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    wb.close()
    assert got[0] == ["server", "database", "id", "name", "region"]
    assert got[3] == ["srv-b", "orders", "3", "x\ty", "eu"]


def test_the_row_cap_counts_all_databases_together(world):
    world["cap"] = 2
    with pytest.raises(HTTPException) as e:
        rq.bundle_results_file(7, "json", claims=CLAIMS)
    assert e.value.status_code == 413
    assert "3 rows together" in str(e.value.detail)
    assert world["audit"] == []


def test_an_unknown_format_is_404(world):
    with pytest.raises(HTTPException) as e:
        rq.bundle_results_file(7, "exe", claims=CLAIMS)
    assert e.value.status_code == 404


def test_no_table_at_all_is_409(world):
    world["rows"] = world["rows"][2:4]
    with pytest.raises(HTTPException) as e:
        rq.bundle_results_file(7, "csv", claims=CLAIMS)
    assert e.value.status_code == 409


# ---- one file per database -------------------------------------------------------

def _members(resp) -> dict[str, bytes]:
    with zipfile.ZipFile(resp.path) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def test_zip_has_one_file_per_database_named_server_and_database(world):
    resp = rq.bundle_results_file(7, "zip", fmt_q="tsv", claims=CLAIMS)
    files = _members(resp)
    assert sorted(files) == ["srv-a__orders.tsv", "srv-b__orders.tsv"]
    assert files["srv-a__orders.tsv"].decode() == "id\tname\r\n1\t***MASKED***\r\n2\t\r\n"
    assert [a[4]["shape"] for a in world["audit"]] == ["zip", "zip"]


def test_zip_of_json_keeps_each_database_own_columns(world):
    files = _members(rq.bundle_results_file(7, "zip", fmt_q="json", claims=CLAIMS))
    a = json.loads(files["srv-a__orders.json"])
    assert a["columns"] == ["id", "name"]
    assert a["rows"][1] == {"id": "2", "name": None}


def test_zip_of_csv_has_no_row_cap(world):
    world["cap"] = 1
    files = _members(rq.bundle_results_file(7, "zip", fmt_q="csv", claims=CLAIMS))
    assert files["srv-b__orders.csv"].decode() == "id,name,region\r\n3,x\ty,eu\r\n"
    with pytest.raises(HTTPException) as e:
        rq.bundle_results_file(7, "zip", fmt_q="xlsx", claims=CLAIMS)
    assert e.value.status_code == 413


def test_zip_member_names_are_safe_and_unique():
    taken: set[str] = set()
    assert rq._bundle_file_name("srv/e", "my db", "csv", taken) == "srv_e__my_db.csv"
    assert rq._bundle_file_name("srv/e", "my db", "csv", taken) == "srv_e__my_db_2.csv"
    assert rq._bundle_file_name("..", "", "csv", taken) == "server__database.csv"


# ---- TSV for one result ----------------------------------------------------------

def test_single_result_tsv(tmp_path, monkeypatch):
    p = tmp_path / "req_42.csv"
    p.write_text("id,name\n1,a\tb\n", encoding="utf-8")
    audit = []
    monkeypatch.setattr(rq.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(rq, "_own_request", lambda rid, uid: {"status": "completed", "csv_file_path": str(p)})
    monkeypatch.setattr(rq.audit_mod, "log", lambda *a, **k: audit.append(a[3:]))
    resp = rq.query_result_tsv(42, None, claims=CLAIMS)
    assert _body(resp).decode() == 'id\tname\r\n1\t"a\tb"\r\n'
    assert resp.headers["content-disposition"] == 'attachment; filename="queryhub_result_42.tsv"'
    assert resp.headers["content-type"].startswith("text/tab-separated-values")
    assert audit == [("web_result_downloaded", {"format": "tsv", "file": p.name})]
