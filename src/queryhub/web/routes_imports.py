"""CSV and XLSX import from the web: upload, preview, submit, status.

The safety model is the Slack import's (`/sql import`):

- `csv_import_enabled` must be on, and the person must pass `can_import`.
- The target must be PostgreSQL, and the person needs DDL on the database.
- The table is always in the `dba` schema. The name is one identifier.
- `import_max_mb` and `import_max_rows` apply. The size cap is enforced while
  the body streams in.
- The submit calls core_import.submit, the same function as the Slack modal.
  It records a `pending` csv_imports row with an `import_submitted` audit row
  and sends the same admin approval card in Slack. An admin approves in Slack
  and executor._import_run does the COPY with the DDL credential.

An XLSX file becomes comma CSV at upload time, so everything after the upload
reads one format. The upload body is the raw file (no multipart): the project
has no multipart parser dependency, and a raw body streams with a simple cap.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import core_import, core_submit, csv_import, db, teams
from .. import config as cfg
from . import body_limit, deps
from .routes_data import _target_by_alias

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", dependencies=[Depends(deps.block_pw_gate)])

PREVIEW_ROWS = 50
UPLOAD_PATH = "/api/imports/upload"


def _gate(claims: dict) -> None:
    """Who may use import at all. The same checks as `/sql import`."""
    deps.require_whitelisted(claims)
    deps.block_if_password_change_required(claims)
    if not csv_import.is_enabled():
        raise deps._error(403, "import_disabled", "Refused: data import is off.")
    if not csv_import.can_import(claims["sub"]):
        raise deps._error(403, "forbidden",
                          "Refused: you do not have import permission. "
                          "Ask the DBA team.")


def _cap_bytes() -> int:
    mb = cfg.get_int("import_max_mb", 50)
    return min(mb * 1024 * 1024, body_limit.UPLOAD_MAX_BYTES)


def _preview(csv_bytes: bytes, delimiter: str) -> dict:
    pc = csv_import.parse_csv(csv_bytes, delimiter, sample=PREVIEW_ROWS)
    if pc.error:
        raise deps._error(422, "import_invalid", pc.error)
    return {
        "columns": [{"name": n, "header": h}
                    for n, h in zip(pc.columns, pc.raw_header + [""] * len(pc.columns))],
        "rowCount": pc.row_count,
        "byteSize": pc.byte_size,
        "rows": pc.sample_rows,
    }


def _delimiter(key: str | None) -> str:
    key = (key or "comma").strip().lower()
    if key not in csv_import.DELIMITERS:
        raise deps._error(400, "bad_request",
                          "Refused: delimiter must be comma, semicolon or tab.")
    return csv_import.DELIMITERS[key]


def _delimiter_key(delim: str) -> str:
    return next((k for k, v in csv_import.DELIMITERS.items() if v == delim), "comma")


def stage(uid: str, raw: bytes, filename: str | None, sheet: str | None,
          delimiter_key: str | None) -> dict:
    """Turn the raw upload into staged CSV and its preview (sync, threadpool)."""
    name = (filename or "").strip()[:200]
    if name.lower().endswith(".xls"):
        raise deps._error(422, "import_invalid",
                          "Refused: the old .xls format is not supported. "
                          "Save the file as .xlsx or as CSV UTF-8.")
    if core_import.is_xlsx(raw, name):
        csv_bytes, sheets, used, err = core_import.xlsx_to_csv(raw, sheet or None)
        if err:
            raise deps._error(422, "import_invalid", err, sheets=sheets or None)
        if csv_bytes is None:
            raise deps._error(422, "import_invalid", "Refused: the sheet has no rows.")
        kind, delim = "xlsx", ","
    else:
        csv_bytes, sheets, used = raw, [], None
        kind, delim = "csv", _delimiter(delimiter_key)
    out = _preview(csv_bytes, delim)
    meta = {"kind": kind, "filename": name, "sheets": sheets, "sheet": used,
            "delimiter": delim}
    upload_id = core_import.stage_upload(uid, csv_bytes, meta)
    return {"uploadId": upload_id, "kind": kind, "filename": name,
            "sheets": sheets, "sheet": used,
            "delimiter": _delimiter_key(delim), **out}


@router.post("/imports/upload")
async def upload(request: Request, filename: str | None = None,
                 sheet: str | None = None, delimiter: str | None = None,
                 claims: dict = Depends(deps.current_user)):
    """Body: the raw file. Query: filename, sheet (XLSX), delimiter (CSV)."""
    await run_in_threadpool(_gate, claims)
    cap = await run_in_threadpool(_cap_bytes)
    chunks: list[bytes] = []
    seen = 0
    async for chunk in request.stream():
        seen += len(chunk)
        if seen > cap:
            raise deps._error(
                413, "payload_too_large",
                f"Refused: the file is over the {cap // 1024 // 1024} MB import "
                f"limit (bot_config.import_max_mb).")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise deps._error(422, "import_invalid", "Refused: the file is empty.")
    return await run_in_threadpool(stage, claims["sub"], raw, filename, sheet, delimiter)


@router.get("/imports/uploads/{upload_id}/preview")
def upload_preview(upload_id: str, delimiter: str | None = None,
                   claims: dict = Depends(deps.current_user)):
    """Read a staged CSV again with another delimiter."""
    _gate(claims)
    got = core_import.load_upload(claims["sub"], upload_id)
    if got is None:
        raise deps._error(404, "not_found",
                          "The upload is gone. It expires after one hour. Upload the file again.")
    data, meta = got
    delim = "," if meta.get("kind") == "xlsx" else _delimiter(delimiter)
    out = _preview(data, delim)
    meta["delimiter"] = delim
    return {"uploadId": upload_id, "kind": meta.get("kind"), "filename": meta.get("filename"),
            "sheets": meta.get("sheets") or [], "sheet": meta.get("sheet"),
            "delimiter": _delimiter_key(delim), **out}


@router.delete("/imports/uploads/{upload_id}", status_code=204)
def upload_drop(upload_id: str, claims: dict = Depends(deps.current_user)):
    core_import.drop_upload(claims["sub"], upload_id)
    return None


class ImportIn(BaseModel):
    uploadId: str = Field(min_length=16, max_length=64)
    connectionId: str
    databaseId: str | None = None
    table: str = Field(min_length=1, max_length=63)
    mode: str = Field(pattern="^(new|existing)$")
    unlogged: bool = False
    delimiter: str | None = None
    # One target name per file column. Left out: the normalized headers.
    columns: list[str] | None = Field(default=None, max_length=1600)
    # One type per column, new table only. Blank means text.
    types: list[str | None] | None = Field(default=None, max_length=1600)


def coldefs_text(names: list[str], types: list[str | None] | None) -> str | None:
    """The `name type, ...` text that csv_import.parse_column_defs validates.
    None when no type was given: the table is then all text, as in Slack."""
    if not types or not any((t or "").strip() for t in types):
        return None
    if len(types) != len(names):
        raise deps._error(422, "import_invalid",
                          f"Refused: you gave {len(types)} type(s) for "
                          f"{len(names)} column(s).")
    return ", ".join(f"{n} {(t or '').strip() or 'text'}" for n, t in zip(names, types))


@router.post("/imports", status_code=201)
def submit_import(body: ImportIn, request: Request,
                  claims: dict = Depends(deps.current_user)):
    _gate(claims)
    uid = claims["sub"]
    if core_submit.kill_switch_on():
        raise deps._error(503, "server_error", core_submit.kill_switch_message().replace("*", ""))
    from .routes_queries import _bot_client, _employment_gate
    client = _bot_client()
    if client is None:
        raise deps._error(409, "conflict",
                          "Refused: an import needs approval in Slack, and Slack is off.")
    target = _target_by_alias(body.connectionId)
    if target is None or teams.effective_grant_for_user(uid, target.id) is None:
        raise deps._error(403, "forbidden", "Refused: you have no access to this connection.")
    if target.engine != "postgres":
        raise deps._error(422, "import_invalid",
                          "Refused: import works on PostgreSQL connections only.")
    database = body.databaseId or target.default_database
    mode = teams.effective_mode_for_database(uid, target.id, database)
    if mode != "ddl":
        raise deps._error(
            403, "forbidden",
            f"Refused: an import creates a table, so it needs a DDL grant on "
            f"{target.alias} / {database}. Your grant there is {(mode or 'none').upper()}.")
    seen: set[str] = set()
    table = csv_import.normalize_column(body.table, 0, seen)
    if not table or table.startswith("col_") or "." in body.table:
        raise deps._error(422, "import_invalid",
                          "Refused: give one table name with letters, digits and "
                          "underscores. The schema is always dba.")
    got = core_import.load_upload(uid, body.uploadId)
    if got is None:
        raise deps._error(404, "not_found",
                          "The upload is gone. It expires after one hour. Upload the file again.")
    data, meta = got
    delimiter = "," if meta.get("kind") == "xlsx" else _delimiter(
        body.delimiter or _delimiter_key(meta.get("delimiter") or ","))
    is_new = body.mode == "new"
    names = body.columns
    text = None
    if is_new and body.types:
        pc = csv_import.parse_csv(data, delimiter, sample=0)
        if pc.error:
            raise deps._error(422, "import_refused", "Refused: " + pc.error)
        try:
            final = core_import.rename_columns(pc, names) if names is not None else pc.columns
        except core_import.ImportRefused as e:
            raise deps._error(422, "import_refused", "Refused: " + e.plain())
        text = coldefs_text(final, body.types)
    _employment_gate(uid, "a data import")
    try:
        res = core_import.submit(
            client, uid=uid, user_name=claims.get("name"), target=target,
            database=database, table=table, is_new=is_new,
            unlogged=body.unlogged if is_new else False, delimiter=delimiter,
            data=data, coldefs_text=text, column_names=names,
            slack_file_id=None, origin="web")
    except core_import.ImportRefused as e:
        raise deps._error(422, "import_refused", "Refused: " + e.plain())
    core_import.drop_upload(uid, body.uploadId)
    imp = res.imp
    return {"id": imp["id"], "status": imp.get("status") or "pending",
            "table": f"dba.{table}", "rowCount": res.parsed.row_count,
            "adminsNotified": res.admins_notified}


@router.get("/imports/{import_id}")
def import_status(import_id: int, claims: dict = Depends(deps.current_user)):
    """The person's own import: its state, for the dialog and the toast."""
    deps.require_whitelisted(claims)
    row = db.fetch_one(
        "SELECT id, status, table_name, database_name, row_count, inserted_rows, "
        "error_message FROM csv_imports WHERE id=%s AND requester_slack_id=%s",
        (import_id, claims["sub"]))
    if row is None:
        raise deps._error(404, "not_found", "No such import.")
    return {"id": row["id"], "status": row["status"], "table": f"dba.{row['table_name']}",
            "database": row["database_name"], "rowCount": row["row_count"],
            "insertedRows": row.get("inserted_rows"), "error": row.get("error_message")}
