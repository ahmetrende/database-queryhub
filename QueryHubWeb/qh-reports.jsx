// QueryHub — database reports (2026-12-10, row 9.6). SSMS "Standard Reports"
// and DBeaver dashboards give the same first answers: the largest tables, the
// indexes and the size of each schema.
//
// The server builds each report from the hourly catalog snapshot in the bot
// DB (GET .../reports/{name}). Nothing runs on the target. The tree's database
// menu opens this screen as its own tab ('reports' kind in qh-app.jsx).
//
// The list is the standard table (qh-table.jsx): column filters and sort.
// Copy puts the rows on the screen on the clipboard as tab-separated text.
// Download CSV saves the same rows.
const { useState: useRep, useEffect: useRepEf } = React;

const QH_REPORTS = [
  { id: 'largest-tables', label: 'Largest tables', hint: 'Tables by total size, with row estimates, indexes and partitions.' },
  { id: 'largest-indexes', label: 'Indexes', hint: 'Every index with its definition. The largest table comes first.' },
  { id: 'schema-summary', label: 'Schema summary', hint: 'Tables, views, functions, size and rows for each schema.' },
];

// 1536 -> '1.5 KB'. '' for an unknown size.
function qhRepBytes(n) {
  if (n === null || n === undefined || n === '' || !Number.isFinite(Number(n))) return '';
  let v = Number(n);
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i === 0 ? String(Math.round(v)) : v.toFixed(v >= 100 ? 0 : 1).replace(/\.0$/, '')) + ' ' + units[i];
}

// 1234567 -> '1,234,567'. '' for an unknown count.
function qhRepCount(n) {
  if (n === null || n === undefined || n === '' || !Number.isFinite(Number(n))) return '';
  return Number(n).toLocaleString('en-US');
}

// The line on top of the report. The snapshot time is local, to the minute.
function qhRepSnapshotLine(at) {
  const ms = Date.parse(at || '');
  if (!Number.isFinite(ms)) return 'The catalog has no snapshot of this database yet.';
  const d = new Date(ms), two = (x) => String(x).padStart(2, '0');
  return 'Snapshot at ' + d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate())
    + ' ' + two(d.getHours()) + ':' + two(d.getMinutes());
}

const QH_REP_KIND = { table: 'Table', partitioned: 'Partitioned table', matview: 'Materialized view', foreign: 'Foreign table' };
const qhRepYesNo = (b) => (b ? 'Yes' : 'No');

// The columns of each report. `cell` draws the value, `csv` is the plain value
// for Copy and Download. Sizes sort as numbers, not as the formatted text.
function qhRepCols(report) {
  const size = (key, label) => ({ key, label, sort: 'number', value: r => r[key], cell: r => qhRepBytes(r[key]), csv: r => r[key], num: true });
  const count = (key, label) => ({ key, label, sort: 'number', value: r => r[key], cell: r => qhRepCount(r[key]), csv: r => r[key], num: true });
  const text = (key, label, filter) => ({ key, label, filter: filter || 'text', sort: 'text', value: r => r[key] });
  if (report === 'largest-indexes') return [
    text('schema', 'Schema', 'values'), text('table', 'Table'), text('name', 'Index'),
    { key: 'unique', label: 'Unique', filter: 'values', sort: 'text', value: r => qhRepYesNo(r.unique) },
    { key: 'primary', label: 'Primary key', filter: 'values', sort: 'text', value: r => qhRepYesNo(r.primary) },
    { key: 'columns', label: 'Columns', filter: 'text', sort: 'text', value: r => (r.columns || []).join(', ') },
    size('tableBytes', 'Table size'),
    { key: 'definition', label: 'Definition', filter: 'text', value: r => r.definition, mono: true },
  ];
  if (report === 'schema-summary') return [
    text('schema', 'Schema'), count('tables', 'Tables'), count('views', 'Views'), count('functions', 'Functions'),
    size('bytes', 'Total size'), count('rows', 'Rows (estimate)'),
  ];
  return [
    text('schema', 'Schema', 'values'), text('name', 'Name'),
    { key: 'kind', label: 'Kind', filter: 'values', sort: 'text', value: r => QH_REP_KIND[r.kind] || r.kind },
    count('rows', 'Rows (estimate)'), size('bytes', 'Total size'), count('indexes', 'Indexes'), count('partitions', 'Partitions'),
  ];
}

function qhRepCellText(col, r) {
  const v = col.csv ? col.csv(r) : col.value(r);
  return v === null || v === undefined ? '' : String(v);
}

// The rows as tab-separated text with a header line. Tabs and line breaks in
// a value become spaces, so each row stays one line.
function qhRepTsv(cols, rows) {
  const clean = (s) => String(s).replace(/[\t\r\n]+/g, ' ');
  return [cols.map(c => clean(c.label)).join('\t')]
    .concat((rows || []).map(r => cols.map(c => clean(qhRepCellText(c, r))).join('\t'))).join('\n') + '\n';
}

// BOM + header + one line per row. The BOM makes a spreadsheet read UTF-8.
function qhRepCsv(cols, rows) {
  const lines = [cols.map(c => qhCsvCell(c.label)).join(',')];
  (rows || []).forEach(r => lines.push(cols.map(c => qhCsvCell(qhRepCellText(c, r))).join(',')));
  return '﻿' + lines.join('\r\n') + '\r\n';
}

function qhRepFileName(conn, db, report) {
  const safe = (s) => String(s || '').replace(/[^A-Za-z0-9._-]+/g, '_');
  return 'queryhub-' + safe(report) + '-' + safe(conn) + '-' + safe(db) + '.csv';
}

function qhRepErrorText(e) {
  if (e && e.status === 404) return 'This report is not available. You have no grant for this database, or the database is gone.';
  return 'Could not load the report. ' + ((e && e.message) || 'Try again.');
}

// One report's table. It mounts again for each report, so the filters and the
// sort of one report never stay on the next one.
function QhReportTable({ report, rows, conn, db, onToast }) {
  const cols = qhRepCols(report);
  const t = useQhTable(cols);
  const shown = t.apply(rows);
  const copy = () => qhCopyText(qhRepTsv(cols, shown)).then(ok => {
    if (onToast) onToast(ok ? 'Copied ' + shown.length + ' rows.' : 'Could not copy. The browser blocked clipboard access.');
  });
  const download = () => {
    const url = URL.createObjectURL(new Blob([qhRepCsv(cols, shown)], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url; a.download = qhRepFileName(conn, db, report);
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return (
    <div className="qh-mcard qh-rep-card">
      <div className="qh-asess-bar">
        <div className="qh-flex1" />
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-rep-copy" disabled={!shown.length} onClick={copy}
                title="Copy the rows in this list as tab-separated text">Copy</button>
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-rep-csv" disabled={!shown.length} onClick={download}
                title="Download the rows in this list as a CSV file">Download CSV</button>
      </div>
      <QhTableNote t={t} shown={shown.length} total={rows.length} noun="rows" />
      <div className="qh-tablewrap"><table className="qh-atable qh-rep-table" data-report={report}>
        <QhTableHead t={t} rows={rows} />
        <tbody>
          {shown.length === 0 && <QhTableNoMatch t={t} colSpan={cols.length} />}
          {shown.map((r, i) => (
            <tr key={i} className="qh-rep-row">
              {cols.map(c => {
                const v = c.cell ? c.cell(r) : c.value(r);
                return <td key={c.key} className={c.num || c.mono ? 'qh-mono' : undefined}>
                  {v === null || v === undefined || v === '' ? <span className="qh-asess-muted">—</span> : v}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

// `conn` and `db` are ids. `label` is what the header shows ("server/db").
function DbReports({ conn, db, label, initial, onToast }) {
  const [report, setReport] = useRep(initial && QH_REPORTS.some(r => r.id === initial) ? initial : QH_REPORTS[0].id);
  const [tick, setTick] = useRep(0);
  const [res, setRes] = useRep(null);
  const key = conn && db ? conn + '\u0000' + db + '\u0000' + report + '\u0000' + tick : '';

  useRepEf(() => {
    if (!key) return undefined;
    let live = true;
    qhApi.catalogReport(conn, db, report)
      .then(r => { if (live) setRes({ key, data: r || {} }); })
      .catch(e => { if (live) setRes({ key, error: e || {} }); });
    return () => { live = false; };
  }, [key]);

  const fresh = res && res.key === key ? res : null;
  const loading = !!key && !fresh;
  const data = fresh && fresh.data;
  const rows = (data && data.rows) || [];
  const meta = QH_REPORTS.find(r => r.id === report) || QH_REPORTS[0];

  let body;
  if (!key) body = <div className="qh-asess-state">Open the reports from a database in the tree.</div>;
  else if (loading) body = <div className="qh-asess-state" aria-busy="true">Loading…</div>;
  else if (fresh.error) body = (
    <div className="qh-asess-state is-error" role="alert">{qhRepErrorText(fresh.error)}
      {' '}<button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(tick + 1)}>Try again</button></div>
  );
  else body = (
    <>
      {(data.notes || []).length > 0 && <div className="qh-asess-notes qh-rep-notes">{data.notes.map((n, i) => <div key={i}>{n}</div>)}</div>}
      {data.truncated && <div className="qh-asess-sum qh-rep-cut">Showing the first {qhRepCount(rows.length)} of {qhRepCount(data.total)} rows.</div>}
      {rows.length === 0
        ? <div className="qh-asess-state qh-rep-empty">{data.snapshotAt ? 'This report has no rows for this database.' : 'The catalog has no snapshot of this database yet. The hourly sync adds it.'}</div>
        : <QhReportTable key={report} report={report} rows={rows} conn={conn} db={db} onToast={onToast} />}
    </>
  );

  return (
    <div className="qh-apad qh-asess qh-rep">
      <div className="qh-aview-head"><div>
        <div className="qh-aview-title">Reports{label ? ' · ' + label : ''}</div>
        <div className="qh-aview-sub">Built from the hourly catalog snapshot in QueryHub. Nothing runs on the server.</div>
      </div></div>
      <div className="qh-asess-bar">
        <select className="qh-select" aria-label="Report" value={report} onChange={(e) => setReport(e.target.value)}>
          {QH_REPORTS.map(r => <option key={r.id} value={r.id}>{r.label}</option>)}
        </select>
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!key || loading} onClick={() => setTick(tick + 1)}>
          {loading ? 'Loading…' : 'Refresh'}</button>
        {data && <span className="qh-asess-at qh-rep-snap" title={data.snapshotAt ? String(data.snapshotAt) : undefined}>{qhRepSnapshotLine(data.snapshotAt)}</span>}
        <div className="qh-flex1" />
        <span className="qh-asess-muted qh-rep-hint">{meta.hint}</span>
      </div>
      {body}
    </div>
  );
}

Object.assign(window, { QH_REPORTS, qhRepBytes, qhRepCount, qhRepSnapshotLine, qhRepCols, qhRepTsv, qhRepCsv,
  qhRepFileName, qhRepErrorText, QhReportTable, DbReports });
