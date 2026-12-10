"""CSV and XLSX import from the web has the same gates as `/sql import`.

The routes run in a small FastAPI app with the session dependencies replaced.
Nothing reaches a database: the gates, the config reads and the core hand-off
are replaced with fakes that record what they receive.
"""
import datetime as dt
import io
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from queryhub import config as cfg
from queryhub import core_import, core_submit, csv_import, executor, teams
from queryhub.web import deps, routes_imports, routes_queries

UID = "U0EXAMPLE001"
CLAIMS = {"sub": UID, "name": "Jordan Ray", "provider": "slack"}
PG = SimpleNamespace(id=7, alias="pg-main", engine="postgres",
                     default_database="app", host="db.example.internal", port=5432)
MSSQL = SimpleNamespace(id=8, alias="ms-main", engine="mssql",
                        default_database="app", host="ms.example.internal", port=1433)
CSV = b"id,User Name\n1,ann\n2,bob\n3,cem\n"


@pytest.fixture
def env(monkeypatch, tmp_path):
    state = {"enabled": True, "can": True, "ints": {}, "target": PG,
             "mode": "ddl", "calls": []}
    monkeypatch.setattr(executor, "IMPORT_DIR", tmp_path)
    monkeypatch.setattr(csv_import, "is_enabled", lambda: state["enabled"])
    monkeypatch.setattr(csv_import, "can_import", lambda uid: state["can"])
    monkeypatch.setattr(cfg, "get_int",
                        lambda key, default=None: state["ints"].get(key, default))
    monkeypatch.setattr(deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(deps, "block_if_password_change_required", lambda c: None)
    monkeypatch.setattr(core_submit, "kill_switch_on", lambda: False)
    monkeypatch.setattr(routes_queries, "_bot_client", lambda: "slack-client")
    monkeypatch.setattr(routes_queries, "_employment_gate", lambda uid, what: None)
    monkeypatch.setattr(routes_imports, "_target_by_alias",
                        lambda alias: state["target"] if alias == state["target"].alias else None)
    monkeypatch.setattr(teams, "effective_grant_for_user", lambda uid, tid: "ddl")
    monkeypatch.setattr(teams, "effective_mode_for_database",
                        lambda uid, tid, dbn: state["mode"])

    def fake_submit(client, **kw):
        state["calls"].append((client, kw))
        pc = csv_import.parse_csv(kw["data"], kw["delimiter"])
        return core_import.SubmitResult({"id": 41, "status": "pending"}, pc, True)
    monkeypatch.setattr(core_import, "submit", fake_submit)

    app = FastAPI()
    app.include_router(routes_imports.router)
    app.dependency_overrides[deps.current_user] = lambda: CLAIMS
    app.dependency_overrides[deps.block_pw_gate] = lambda: None
    state["client"] = TestClient(app)
    return state


def _upload(env, body, **params):
    return env["client"].post("/api/imports/upload", content=body, params=params,
                              headers={"Content-Type": "application/octet-stream"})


def _submit(env, upload_id, **over):
    body = {"uploadId": upload_id, "connectionId": env["target"].alias,
            "databaseId": "app", "table": "people", "mode": "new"}
    body.update(over)
    return env["client"].post("/api/imports", json=body)


# --- gates -------------------------------------------------------------------

def test_upload_is_refused_while_the_flag_is_off(env):
    env["enabled"] = False
    r = _upload(env, CSV, filename="a.csv")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "import_disabled"


def test_upload_is_refused_without_import_permission(env):
    env["can"] = False
    r = _upload(env, CSV, filename="a.csv")
    assert r.status_code == 403
    assert "import permission" in r.json()["detail"]["message"]


def test_submit_is_refused_on_a_non_postgres_connection(env):
    up = _upload(env, CSV, filename="a.csv").json()
    env["target"] = MSSQL
    r = _submit(env, up["uploadId"])
    assert r.status_code == 422
    assert "PostgreSQL" in r.json()["detail"]["message"]
    assert env["calls"] == []


def test_submit_refuses_a_table_outside_the_dba_schema(env):
    up = _upload(env, CSV, filename="a.csv").json()
    r = _submit(env, up["uploadId"], table="public.users")
    assert r.status_code == 422
    assert "dba" in r.json()["detail"]["message"]
    assert env["calls"] == []


def test_submit_needs_ddl_on_the_database(env):
    up = _upload(env, CSV, filename="a.csv").json()
    env["mode"] = "rw"
    r = _submit(env, up["uploadId"])
    assert r.status_code == 403
    assert "DDL" in r.json()["detail"]["message"]
    assert env["calls"] == []


def test_a_file_over_import_max_mb_is_refused_while_it_streams(env):
    env["ints"]["import_max_mb"] = 1
    r = _upload(env, b"a\n" + b"x\n" * (1024 * 1024), filename="big.csv")
    assert r.status_code == 413
    assert list(executor.IMPORT_DIR.glob("upload_*")) == []


def test_a_file_over_import_max_rows_is_refused(env):
    env["ints"]["import_max_rows"] = 2
    r = _upload(env, CSV, filename="a.csv")
    assert r.status_code == 422
    assert "row limit" in r.json()["detail"]["message"]


def test_the_upload_route_has_a_higher_body_ceiling_than_other_routes():
    from queryhub.web import body_limit
    assert routes_imports.UPLOAD_PATH in body_limit.UPLOAD_PATHS
    assert body_limit.UPLOAD_MAX_BYTES >= 50 * 1024 * 1024 > body_limit.MAX_BODY_BYTES


# --- parsing -----------------------------------------------------------------

def test_csv_preview_shows_columns_rows_and_count(env):
    r = _upload(env, CSV, filename="a.csv")
    assert r.status_code == 200
    j = r.json()
    assert [c["name"] for c in j["columns"]] == ["id", "user_name"]
    assert [c["header"] for c in j["columns"]] == ["id", "User Name"]
    assert j["rowCount"] == 3
    assert j["rows"][0] == ["1", "ann"]
    assert j["kind"] == "csv"


def test_csv_preview_reads_another_delimiter(env):
    up = _upload(env, b"a;b\n1;2\n", filename="a.csv").json()
    assert len(up["columns"]) == 1
    j = env["client"].get(f"/api/imports/uploads/{up['uploadId']}/preview",
                          params={"delimiter": "semicolon"}).json()
    assert [c["name"] for c in j["columns"]] == ["a", "b"]


def _xlsx(rows, formula=None):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    for row in rows:
        ws.append(row)
    if formula:
        ws[formula[0]] = formula[1]
    wb.create_sheet("Other")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_values_become_text_and_dates_become_iso():
    data = _xlsx([["id", "when", "ok", "amount"],
                  [1, dt.datetime(2026, 3, 4), True, 2.5],
                  [2.0, dt.datetime(2026, 3, 4, 10, 30), False, None]])
    out, sheets, used, err = core_import.xlsx_to_csv(data)
    assert err is None
    assert sheets == ["Data", "Other"] and used == "Data"
    assert out.decode().splitlines() == [
        "id,when,ok,amount",
        "1,2026-03-04,true,2.5",
        "2,2026-03-04 10:30:00,false,",
    ]


def test_xlsx_formula_without_a_saved_value_is_refused():
    # openpyxl writes the formula and no cached value, like a file that was
    # generated by a script and never opened in Excel.
    data = _xlsx([["a", "b"], [1, 2]], formula=("B2", "=A2*2"))
    out, _, _, err = core_import.xlsx_to_csv(data)
    assert out is None
    assert "B2" in err and "no saved value" in err


def test_xlsx_upload_goes_through_the_same_preview(env):
    data = _xlsx([["Name", "Joined"], ["ann", dt.datetime(2025, 1, 2)]])
    j = _upload(env, data, filename="people.xlsx").json()
    assert j["kind"] == "xlsx" and j["sheet"] == "Data"
    assert [c["name"] for c in j["columns"]] == ["name", "joined"]
    assert j["rows"] == [["ann", "2025-01-02"]]


def test_the_old_xls_format_is_refused(env):
    r = _upload(env, b"\xd0\xcf\x11\xe0", filename="old.xls")
    assert r.status_code == 422
    assert ".xlsx" in r.json()["detail"]["message"]


# --- hand-off ----------------------------------------------------------------

def test_web_submit_hands_off_to_the_core_and_drops_the_upload(env):
    up = _upload(env, CSV, filename="a.csv").json()
    r = _submit(env, up["uploadId"], columns=["id", "full name"], types=["int", ""])
    assert r.status_code == 201, r.text
    assert r.json()["id"] == 41 and r.json()["table"] == "dba.people"
    client, kw = env["calls"][0]
    assert client == "slack-client"
    assert kw["uid"] == UID and kw["target"] is PG and kw["database"] == "app"
    assert kw["table"] == "people" and kw["is_new"] is True
    assert kw["delimiter"] == "," and kw["data"] == CSV
    assert kw["column_names"] == ["id", "full name"]
    assert kw["coldefs_text"] == "id int, full_name text"
    assert kw["origin"] == "web" and kw["slack_file_id"] is None
    assert list(executor.IMPORT_DIR.glob("upload_*")) == []


def test_slack_and_web_call_the_core_with_the_same_arguments(env, monkeypatch):
    from queryhub.slack_app import handlers
    monkeypatch.setattr(handlers, "_download_csv_bytes", lambda client, fid: CSV)
    monkeypatch.setattr(handlers.notifications, "dm_requester", lambda *a, **k: None)
    parsed = {"delimiter_key": "comma", "table_name": "people",
              "table_mode": handlers.modal.IMPORT_MODE_NEW, "file_id": "F0EXAMPLE",
              "database": "app", "unlogged": False, "coldefs_text": None}
    handlers._process_import("slack-client", {"id": UID, "name": "Jordan Ray"}, parsed, PG)
    up = _upload(env, CSV, filename="a.csv").json()
    assert _submit(env, up["uploadId"]).status_code == 201
    (_, slack_kw), (_, web_kw) = env["calls"]
    assert set(slack_kw) == set(web_kw)
    same = ("uid", "target", "database", "table", "is_new", "unlogged",
            "delimiter", "data", "coldefs_text")
    assert {k: slack_kw[k] for k in same} == {k: web_kw[k] for k in same}
    assert slack_kw["origin"] == "slack" and web_kw["origin"] == "web"


def test_a_refusal_from_the_core_becomes_a_422_and_keeps_the_upload(env, monkeypatch):
    def refuse(client, **kw):
        raise core_import.ImportRefused("`dba.people` already exists.")
    monkeypatch.setattr(core_import, "submit", refuse)
    up = _upload(env, CSV, filename="a.csv").json()
    r = _submit(env, up["uploadId"])
    assert r.status_code == 422
    assert r.json()["detail"]["message"] == "Refused: dba.people already exists."
    assert core_import.load_upload(UID, up["uploadId"]) is not None


def test_another_person_cannot_read_an_upload():
    assert core_import.load_upload("U0EXAMPLE999", "x" * 24) is None
