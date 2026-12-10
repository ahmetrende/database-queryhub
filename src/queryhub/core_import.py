"""Transport-agnostic CSV import submit. The Slack modal and the web share it.

`submit()` is the part of an import that both doors must do the same way:

1. Parse and validate the file (csv_import.parse_csv: UTF-8, header, caps).
2. Check the target table in the `dba` schema with the RO credential.
3. Validate the optional column names and column types.
4. Insert the `csv_imports` row as `pending` with an `import_submitted` audit
   row, in one transaction.
5. Write the file under IMPORT_DIR as `import_<id>.csv`.
6. Send the admin approval card (notifications.notify_admins_import).

Approval stays in Slack, and executor._import_run does the COPY. The caller
does the gates before it calls this: the feature flag, the kill switch,
`can_import`, the DDL grant on the database and the engine.

This module also turns an XLSX workbook into CSV bytes, and keeps a web
upload on disk between the upload and the submit.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from . import csv_import

log = logging.getLogger(__name__)


class ImportRefused(Exception):
    """The import cannot go on. `kind` is `refused` (the file or the table is
    wrong) or `check` (QueryHub could not read the target table)."""

    def __init__(self, message: str, kind: str = "refused"):
        super().__init__(message)
        self.message = message
        self.kind = kind

    def slack_text(self) -> str:
        if self.kind == "check":
            return f":x: *CSV import:* {self.message}"
        return f":x: *CSV import refused:* {self.message}"

    def plain(self) -> str:
        """The message without Slack markup, for the web."""
        return self.message.replace("*", "").replace("`", "")


@dataclass
class SubmitResult:
    imp: dict
    parsed: csv_import.ParsedCsv
    admins_notified: bool


def _table_state(target, database: str, table: str) -> tuple[bool, list[str]]:
    """Does dba.<table> exist, and which columns does it have? RO credential,
    information_schema only."""
    import psycopg

    from . import config as cfg
    from . import targets
    ro_user, ro_pw = targets.get_credentials(target.id, "ro")
    with psycopg.connect(host=target.host, port=target.port, dbname=database,
                         user=ro_user, password=ro_pw, connect_timeout=10,
                         **cfg.target_ssl_kwargs(target.host)) as conn, \
            conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema='dba' AND table_name=%s", (table,))
        exists = cur.fetchone() is not None
        cols: list[str] = []
        if exists:
            cur.execute("SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='dba' AND table_name=%s", (table,))
            cols = [r[0] for r in cur.fetchall()]
    return exists, cols


def rename_columns(parsed: csv_import.ParsedCsv, names: list[str]) -> list[str]:
    """Apply the column names that the person chose, one per file column.
    Each name goes through the same normalizer as a header cell."""
    if len(names) != len(parsed.columns):
        raise ImportRefused(
            f"You gave {len(names)} column name(s) but the file has "
            f"{len(parsed.columns)}. Give one name for each column.")
    seen: set[str] = set()
    out = []
    for i, raw in enumerate(names):
        given = (raw or "").strip() or parsed.columns[i]
        out.append(csv_import.normalize_column(given, i, seen))
    return out


def submit(client, *, uid: str, user_name: str | None, target, database: str,
           table: str, is_new: bool, unlogged: bool, delimiter: str,
           data: bytes, coldefs_text: str | None = None,
           column_names: list[str] | None = None,
           slack_file_id: str | None = None, origin: str = "slack") -> SubmitResult:
    """Validate the file and the target table, record the pending import and
    send the admin approval card. Raises ImportRefused."""
    from . import admins, audit, db, executor
    from .slack_app import notifications

    pc = csv_import.parse_csv(data, delimiter)
    if pc.error:
        raise ImportRefused(pc.error)
    if column_names is not None:
        pc.columns = rename_columns(pc, column_names)

    try:
        exists, existing_cols = _table_state(target, database, table)
    except Exception as e:  # noqa: BLE001
        raise ImportRefused(
            f"the bot could not check the target table `dba.{table}`: "
            f"{str(e).splitlines()[0] if str(e) else type(e).__name__}",
            kind="check") from None

    if is_new and exists:
        raise ImportRefused(
            f"`dba.{table}` already exists. Use the 'existing table' option to "
            f"add rows to it, or pick a new name.")
    if not is_new and not exists:
        raise ImportRefused(
            f"`dba.{table}` does not exist. Use the 'new table' option to create it.")
    if not is_new:
        missing = [c for c in pc.columns if c not in existing_cols]
        if missing:
            raise ImportRefused(
                f"the CSV columns {', '.join('`' + m + '`' for m in missing)} are "
                f"not in `dba.{table}`. The CSV header must use only the table's "
                f"columns.")

    column_defs = None
    if is_new and coldefs_text:
        column_defs, cd_err = csv_import.parse_column_defs(coldefs_text, len(pc.columns))
        if cd_err:
            raise ImportRefused(cd_err)

    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO csv_imports "
            "(requester_slack_id, requester_name, target_server_id, database_name, "
            " table_name, is_new_table, unlogged, delimiter, columns, column_defs, "
            " row_count, byte_size, slack_file_id, status) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,'pending') "
            "RETURNING id",
            (uid, user_name, target.id, database, table, is_new,
             bool(unlogged) if is_new else False, delimiter,
             json.dumps(pc.columns),
             json.dumps(column_defs) if column_defs else None,
             pc.row_count, pc.byte_size, slack_file_id),
        )
        import_id = cur.fetchone()["id"]
        audit.log_in(cur, None, uid, user_name, "import_submitted", {
            "import_id": import_id, "table": f"dba.{table}",
            "is_new_table": is_new, "row_count": pc.row_count,
            "target_alias": target.alias, "database": database,
            "origin": origin,
        })

    executor.IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = executor.IMPORT_DIR / f"import_{import_id}.csv"
    csv_path.write_bytes(data)
    db.execute("UPDATE csv_imports SET csv_file_path=%s WHERE id=%s",
               (str(csv_path), import_id))

    imp = db.fetch_one("SELECT * FROM csv_imports WHERE id=%s", (import_id,))
    if imp is None:
        raise RuntimeError(f"import {import_id} vanished after insert")
    if not admins.list_active():
        return SubmitResult(imp, pc, admins_notified=False)
    notifications.notify_admins_import(client, imp, pc)
    return SubmitResult(imp, pc, admins_notified=True)


# --- XLSX -------------------------------------------------------------------

_XLSX_ERRORS = frozenset({"#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!",
                          "#REF!", "#VALUE!", "#SPILL!", "#CALC!"})


def is_xlsx(data: bytes, filename: str | None) -> bool:
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        return True
    if name.endswith(".csv") or name.endswith(".txt") or name.endswith(".tsv"):
        return False
    return data[:4] == b"PK\x03\x04"


def cell_text(v) -> str:
    """One XLSX cell as text. Dates are ISO 8601."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, _dt.datetime):
        if v.tzinfo is None and v.time() == _dt.time(0, 0):
            return v.date().isoformat()
        return v.isoformat(sep=" ")
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v)


def _is_formula(v) -> bool:
    if isinstance(v, str):
        return v.startswith("=")
    return hasattr(v, "text") and str(getattr(v, "text", "")).startswith("=")


def xlsx_to_csv(data: bytes, sheet: str | None = None
                ) -> tuple[bytes | None, list[str], str | None, str | None]:
    """Read one sheet as text and write it as comma CSV.

    Returns (csv_bytes, sheet_names, used_sheet, error). A formula with no
    saved value, or with an error value, is refused: the file has no value to
    import there."""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    from . import config as cfg
    try:
        values_wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        formula_wb = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception:  # noqa: BLE001
        return None, [], None, ("QueryHub could not read this file as XLSX. "
                                "Save it again in Excel as .xlsx, or as CSV UTF-8.")
    try:
        names = list(values_wb.sheetnames)
        if not names:
            return None, [], None, "The workbook has no sheets."
        used = sheet if sheet else names[0]
        if used not in names:
            return None, names, None, f"The workbook has no sheet named '{used}'."
        max_rows = cfg.get_int("import_max_rows", 100000)
        vals = values_wb[used].iter_rows(values_only=True)
        forms = formula_wb[used].iter_rows(values_only=True)
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        width = None
        written = 0
        for rno, (vrow, frow) in enumerate(zip(vals, forms), start=1):
            vrow = list(vrow or ())
            frow = list(frow or ())
            for ci, fv in enumerate(frow):
                if not _is_formula(fv):
                    continue
                cv = vrow[ci] if ci < len(vrow) else None
                ref = f"{get_column_letter(ci + 1)}{rno}"
                if cv is None:
                    return None, names, used, (
                        f"Cell {ref} has a formula with no saved value. Open the "
                        f"file in Excel, save it, then upload it again.")
                if isinstance(cv, str) and cv in _XLSX_ERRORS:
                    return None, names, used, (
                        f"Cell {ref} has a formula error ({cv}). Correct it in "
                        f"Excel, then upload the file again.")
            cells = [cell_text(v) for v in vrow]
            if width is None:
                while cells and not cells[-1].strip():
                    cells.pop()
                if not cells:
                    continue  # blank rows above the header
                width = len(cells)
                writer.writerow(cells)
                continue
            if not any(c.strip() for c in cells):
                continue
            extra = [i for i, c in enumerate(cells[width:], start=width) if c.strip()]
            if extra:
                ref = f"{get_column_letter(extra[0] + 1)}{rno}"
                return None, names, used, (
                    f"Cell {ref} has a value, but its column has no header. Add a "
                    f"header for that column, or clear the cell.")
            cells = (cells + [""] * width)[:width]
            writer.writerow(cells)
            written += 1
            if written > max_rows:
                break  # parse_csv reports the row limit
        if width is None:
            return None, names, used, "The sheet is empty."
        return out.getvalue().encode("utf-8"), names, used, None
    finally:
        values_wb.close()
        formula_wb.close()


# --- web upload staging -----------------------------------------------------

UPLOAD_TTL_SEC = 3600
_UPLOAD_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _owner(uid: str) -> str:
    return hashlib.sha256(uid.encode()).hexdigest()[:16]


def _paths(uid: str, upload_id: str) -> tuple[Path, Path]:
    from . import executor
    base = executor.IMPORT_DIR / f"upload_{_owner(uid)}_{upload_id}"
    return base.with_suffix(".csv"), base.with_suffix(".json")


def sweep_uploads(now: float | None = None) -> int:
    """Delete staged uploads older than UPLOAD_TTL_SEC. Returns the count."""
    from . import executor
    now = time.time() if now is None else now
    n = 0
    try:
        for p in executor.IMPORT_DIR.glob("upload_*"):
            try:
                if now - p.stat().st_mtime > UPLOAD_TTL_SEC:
                    p.unlink(missing_ok=True)
                    n += 1
            except OSError:
                pass
    except OSError:
        pass
    return n


def stage_upload(uid: str, csv_bytes: bytes, meta: dict) -> str:
    """Keep an uploaded file (already CSV) until the submit. Only its owner can
    read it back: the owner hash is part of the file name."""
    from . import executor
    executor.IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    sweep_uploads()
    upload_id = secrets.token_urlsafe(18)
    data_path, meta_path = _paths(uid, upload_id)
    fd = os.open(data_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(csv_bytes)
    meta_path.write_text(json.dumps(meta))
    return upload_id


def load_upload(uid: str, upload_id: str) -> tuple[bytes, dict] | None:
    if not _UPLOAD_ID.match(upload_id or ""):
        return None
    data_path, meta_path = _paths(uid, upload_id)
    try:
        return data_path.read_bytes(), json.loads(meta_path.read_text())
    except (OSError, ValueError):
        return None


def drop_upload(uid: str, upload_id: str) -> None:
    if not _UPLOAD_ID.match(upload_id or ""):
        return
    for p in _paths(uid, upload_id):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
