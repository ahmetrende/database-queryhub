// QueryHub — Import data (2026-12-10, gap D1).
//
// A CSV or XLSX file goes into a table in the `dba` schema of a PostgreSQL
// database. The safety model is the Slack import's (`/sql import`): the server
// checks the feature flag, the import permission, PostgreSQL, DDL on the
// database and the size and row limits. An admin approves in Slack, then the
// file is loaded in one transaction.
//
// Steps in the dialog: pick a file, read the preview, set the table and the
// columns, send it. The answer is the import id and its state.
//
// The database menu in the tree shows "Import data" only when
// qhImportCanShow() is true. That is a hint: the server checks again.

// The types the server accepts (csv_import._ALLOWED_TYPES). Blank means text.
const QH_IMPORT_TYPES = ['text', 'varchar(255)', 'int', 'bigint', 'numeric', 'numeric(18,2)',
  'boolean', 'date', 'timestamp', 'timestamptz', 'uuid', 'jsonb'];

const QH_IMPORT_DELIMS = [['comma', 'Comma ,'], ['semicolon', 'Semicolon ;'], ['tab', 'Tab']];

// Show "Import data" for this database? The person may import (GET /me
// `canImport`), and the connection is PostgreSQL.
function qhImportCanShow(user, conn, db) {
  if (!user || !user.canImport || !conn || !db) return false;
  return qhEngineId(conn.engine) === 'postgres' && /postgres/i.test(String(conn.engine || ''));
}

// The table name check the server does, so the person sees it before sending.
// One identifier: letters, digits and underscores. No schema: it is always dba.
function qhImportTableError(name) {
  const s = String(name || '').trim();
  if (!s) return 'Type a table name.';
  if (s.includes('.')) return 'Type the table name only. The schema is always dba.';
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(s)) return 'Use letters, digits and underscores. Start with a letter.';
  if (s.length > 63) return 'Use at most 63 characters.';
  return '';
}

// The POST /imports body. A column name left blank keeps the name from the
// file. Types go out only for a new table, and only when one is set.
function qhImportBody(s) {
  const cols = (s.preview && s.preview.columns) || [];
  const names = cols.map((c, i) => String((s.names && s.names[i]) || '').trim() || c.name);
  const body = {
    uploadId: s.preview.uploadId, connectionId: s.conn.id, databaseId: s.db.id,
    table: String(s.table || '').trim(), mode: s.mode === 'existing' ? 'existing' : 'new',
    unlogged: s.mode !== 'existing' && !!s.unlogged,
    delimiter: s.preview.delimiter || 'comma', columns: names,
  };
  const types = cols.map((c, i) => String((s.types && s.types[i]) || '').trim());
  if (body.mode === 'new' && types.some(Boolean)) body.types = types;
  return body;
}

// One line for the result: the id, the row count and where it goes.
function qhImportDoneText(r) {
  if (!r) return '';
  const n = Number(r.rowCount || 0);
  return 'Import #' + r.id + ' is waiting for approval in Slack: ' + n.toLocaleString('en-US')
    + (n === 1 ? ' row' : ' rows') + ' into ' + r.table + '.'
    + (r.adminsNotified === false ? ' No admin is active now. Ask the DBA team.' : '');
}

function ImportDataDialog({ conn, db, onClose, onToast }) {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState('');
  const [file, setFile] = React.useState(null);
  const [delim, setDelim] = React.useState('comma');
  const [preview, setPreview] = React.useState(null);
  const [table, setTable] = React.useState('');
  const [mode, setMode] = React.useState('new');
  const [unlogged, setUnlogged] = React.useState(false);
  const [names, setNames] = React.useState([]);
  const [types, setTypes] = React.useState([]);
  const [done, setDone] = React.useState(null);
  const sent = React.useRef(false);
  const uploadRef = React.useRef(null);
  uploadRef.current = preview && preview.uploadId;

  // A closed dialog removes its upload from the server. A sent one is gone already.
  React.useEffect(() => () => {
    if (uploadRef.current && !sent.current) qhApi.importDrop(uploadRef.current).catch(() => {});
  }, []);

  const show = (p) => {
    setPreview(p);
    setNames(p.columns.map(() => ''));
    setTypes(p.columns.map(() => ''));
    if (!table && p.filename) setTable(String(p.filename).replace(/\.[^.]*$/, '').toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 63));
  };
  const run = (p) => { setBusy(true); setErr(''); return p.then(show).catch(e => setErr((e && e.message) || 'The upload failed.')).finally(() => setBusy(false)); };
  const pick = (f) => {
    if (!f) return;
    if (preview && preview.uploadId) qhApi.importDrop(preview.uploadId).catch(() => {});
    setFile(f); setPreview(null);
    run(qhApi.importUpload(f, { delimiter: delim }));
  };
  const changeDelim = (d) => {
    setDelim(d);
    if (preview && preview.kind === 'csv') run(qhApi.importPreview(preview.uploadId, d));
  };
  const changeSheet = (sh) => {
    if (!file) return;
    if (preview && preview.uploadId) qhApi.importDrop(preview.uploadId).catch(() => {});
    run(qhApi.importUpload(file, { sheet: sh }));
  };
  const tableErr = qhImportTableError(table);
  const send = () => {
    if (!preview || tableErr) return;
    setBusy(true); setErr('');
    qhApi.importSubmit(qhImportBody({ preview, conn, db, table, mode, unlogged, names, types }))
      .then(r => { sent.current = true; setDone(r); if (onToast) onToast(qhImportDoneText(r)); })
      .catch(e => setErr((e && e.message) || 'The import was not sent.'))
      .finally(() => setBusy(false));
  };
  const refresh = () => {
    if (!done) return;
    qhApi.importStatus(done.id).then(s => setDone(d => ({ ...d, status: s.status, insertedRows: s.insertedRows, error: s.error })))
      .catch(e => setErr((e && e.message) || 'Could not read the state.'));
  };
  const cols = (preview && preview.columns) || [];

  return (
    <QhModal onClose={onClose} panelClass="qh-import-modal">
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Import data</div>
          <div className="qh-modal-sub">{conn.name}/{db.name} · schema dba · an admin approves in Slack</div>
        </div>
        <button className="qh-icon-btn" onClick={onClose} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        {done ? (
          <div className="qh-field" data-qh-import="done">
            <div>{qhImportDoneText(done)}</div>
            <div className="qh-field-lbl">State: {done.status}{done.insertedRows != null ? ' · ' + done.insertedRows + ' rows loaded' : ''}</div>
            {done.error && <div className="qh-field-err">{done.error}</div>}
          </div>
        ) : (<>
          <div className="qh-field">
            <div className="qh-field-lbl">File (CSV UTF-8 or XLSX)</div>
            <input type="file" accept=".csv,.txt,.tsv,.xlsx" disabled={busy} onChange={(e) => pick(e.target.files && e.target.files[0])} />
          </div>
          {(!preview || preview.kind === 'csv') && (
            <div className="qh-field">
              <div className="qh-field-lbl">Delimiter</div>
              <select className="qh-input" value={delim} disabled={busy} onChange={(e) => changeDelim(e.target.value)}>
                {QH_IMPORT_DELIMS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </div>
          )}
          {preview && preview.kind === 'xlsx' && preview.sheets.length > 1 && (
            <div className="qh-field">
              <div className="qh-field-lbl">Sheet</div>
              <select className="qh-input" value={preview.sheet || ''} disabled={busy} onChange={(e) => changeSheet(e.target.value)}>
                {preview.sheets.map(sh => <option key={sh} value={sh}>{sh}</option>)}
              </select>
            </div>
          )}
          {busy && <div className="qh-field-lbl">Reading the file…</div>}
          {preview && (<>
            <div className="qh-field-lbl">{preview.rowCount.toLocaleString('en-US')} rows · {cols.length} columns · first {Math.min(50, preview.rows.length)} rows below</div>
            <div className="qh-import-preview" style={{ maxHeight: 220, overflow: 'auto' }}>
              <table className="qh-table">
                <thead><tr>{cols.map(c => <th key={c.name} title={c.header}>{c.name}</th>)}</tr></thead>
                <tbody>{preview.rows.map((r, ri) => <tr key={ri}>{cols.map((c, ci) => <td key={ci}>{r[ci]}</td>)}</tr>)}</tbody>
              </table>
            </div>
            <div className="qh-field">
              <div className="qh-field-lbl">Table</div>
              <div className="qh-seg">
                <button className={'qh-seg-opt' + (mode === 'new' ? ' is-active' : '')} onClick={() => setMode('new')}>New table</button>
                <button className={'qh-seg-opt' + (mode === 'existing' ? ' is-active' : '')} onClick={() => setMode('existing')}>Add rows to an existing table</button>
              </div>
              <input className="qh-input" value={table} placeholder="table_name" aria-label="Table name"
                onChange={(e) => setTable(e.target.value)} />
              {table && tableErr && <div className="qh-field-err">{tableErr}</div>}
              {mode === 'new' && <label><input type="checkbox" checked={unlogged} onChange={(e) => setUnlogged(e.target.checked)} /> Unlogged table (faster, not crash-safe)</label>}
            </div>
            <div className="qh-field">
              <div className="qh-field-lbl">Columns{mode === 'new' ? ' and types (blank type = text)' : ' (names must exist in the table)'}</div>
              <datalist id="qh-import-types">{QH_IMPORT_TYPES.map(t => <option key={t} value={t} />)}</datalist>
              {cols.map((c, i) => (
                <div key={i} className="qh-import-col" style={{ display: 'flex', gap: 6, marginBottom: 4 }}>
                  <span style={{ minWidth: 120 }} title="Header in the file">{c.header || c.name}</span>
                  <input className="qh-input" value={names[i] || ''} placeholder={c.name} aria-label={'Column name for ' + (c.header || c.name)}
                    onChange={(e) => setNames(a => a.map((x, j) => (j === i ? e.target.value : x)))} />
                  {mode === 'new' && <input className="qh-input" list="qh-import-types" value={types[i] || ''} placeholder="text" aria-label={'Type for ' + (c.header || c.name)}
                    onChange={(e) => setTypes(a => a.map((x, j) => (j === i ? e.target.value : x)))} />}
                </div>
              ))}
            </div>
          </>)}
          {err && <div className="qh-field-err" role="alert">{err}</div>}
        </>)}
      </div>
      <div className="qh-modal-foot">
        {done ? (<>
          <button className="qh-btn qh-btn-ghost" onClick={refresh}>Refresh state</button>
          <button className="qh-btn qh-btn-primary" onClick={onClose}>Close</button>
        </>) : (<>
          <button className="qh-btn qh-btn-ghost" onClick={onClose}>Cancel</button>
          <button className="qh-btn qh-btn-primary" disabled={busy || !preview || !!tableErr} onClick={send}>Send for approval</button>
        </>)}
      </div>
    </QhModal>
  );
}

Object.assign(window, { QH_IMPORT_TYPES, qhImportCanShow, qhImportTableError, qhImportBody, qhImportDoneText, ImportDataDialog });
