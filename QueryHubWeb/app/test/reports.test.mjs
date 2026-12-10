// Database reports (2026-12-10, row 9.6).
//
//   * The pure rules: sizes, counts, the snapshot line, the columns, Copy and CSV.
//   * The API path of catalogReport and the wiring: tree menu, app tab, loaders.
//   * Mounted (jsdom): the picker, the table, the sort, the snapshot line, the
//     notes of an engine without sizes, an empty catalog and a refused read.
//
// jsdom rule: compare booleans or text, never pass a DOM node to assert.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };
const HERE = dirname(fileURLToPath(import.meta.url));

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-reports.jsx');

const AT = '2026-12-10T09:00:00Z';
const NO_INDEX_SIZE = 'The snapshot does not hold the size of an index. The list shows each index with the size of its table, largest table first.';
const NO_SIZES = 'The snapshot has no sizes for this database. The engine does not report them, so the size columns are empty.';
const TABLES = [
  { schema: 'public', name: 'events', kind: 'partitioned', rows: 50000, bytes: 4194304, indexes: 1, partitions: 12 },
  { schema: 'public', name: 'orders', kind: 'table', rows: 1200, bytes: 90112, indexes: 2, partitions: null },
  { schema: 'sales', name: 'staging', kind: 'table', rows: null, bytes: null, indexes: 0, partitions: null },
];
const INDEXES = [
  { schema: 'public', table: 'events', name: 'events_pkey', definition: 'CREATE UNIQUE INDEX events_pkey ON public.events USING btree (id)',
    unique: true, primary: true, columns: ['id'], tableBytes: 4194304 },
  { schema: 'public', table: 'orders', name: 'orders_user_idx', definition: 'CREATE INDEX orders_user_idx ON public.orders USING btree (user_id)',
    unique: false, primary: false, columns: ['user_id'], tableBytes: 90112 },
];
const answer = (report, rows, extra) => ({ report, title: report, engine: 'postgres', snapshotAt: AT, sizes: true,
  total: rows.length, truncated: false, rows, notes: report === 'largest-indexes' ? [NO_INDEX_SIZE] : [], ...extra });

// ---------- pure rules ----------

test('sizes and counts read as a person writes them', () => {
  assert.equal(pure.qhRepBytes(0), '0 B');
  assert.equal(pure.qhRepBytes(1536), '1.5 KB');
  assert.equal(pure.qhRepBytes(4194304), '4 MB');
  assert.equal(pure.qhRepBytes(5 * 1024 ** 3), '5 GB');
  assert.equal(pure.qhRepBytes(null), '', 'an unknown size is empty, not 0 B');
  assert.equal(pure.qhRepCount(1234567), '1,234,567');
  assert.equal(pure.qhRepCount(undefined), '');
});

test('the snapshot line names the time, or says there is no snapshot', () => {
  assert.match(pure.qhRepSnapshotLine(AT), /^Snapshot at \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.equal(pure.qhRepSnapshotLine(null), 'The catalog has no snapshot of this database yet.');
  assert.equal(pure.qhRepSnapshotLine('not a date'), 'The catalog has no snapshot of this database yet.');
});

test('each report has its own columns', () => {
  const labels = (r) => pure.qhRepCols(r).map(c => c.label);
  assert.deepEqual(labels('largest-tables'), ['Schema', 'Name', 'Kind', 'Rows (estimate)', 'Total size', 'Indexes', 'Partitions']);
  assert.deepEqual(labels('largest-indexes'), ['Schema', 'Table', 'Index', 'Unique', 'Primary key', 'Columns', 'Table size', 'Definition']);
  assert.deepEqual(labels('schema-summary'), ['Schema', 'Tables', 'Views', 'Functions', 'Total size', 'Rows (estimate)']);
  assert.deepEqual(pure.QH_REPORTS.map(r => r.id), ['largest-tables', 'largest-indexes', 'schema-summary']);
});

test('Copy gives tab-separated raw values, CSV guards formula text', () => {
  const cols = pure.qhRepCols('largest-tables');
  const tsv = pure.qhRepTsv(cols, [TABLES[1], { ...TABLES[2], name: 'a\tb' }]).split('\n');
  assert.equal(tsv[0], 'Schema\tName\tKind\tRows (estimate)\tTotal size\tIndexes\tPartitions');
  assert.equal(tsv[1], 'public\torders\tTable\t1200\t90112\t2\t', 'sizes stay in bytes for a spreadsheet');
  assert.equal(tsv[2], 'sales\ta b\tTable\t\t\t0\t', 'a tab inside a value becomes a space');
  const csv = pure.qhRepCsv(cols, [{ ...TABLES[1], name: '=cmd()' }]);
  assert.equal(csv.charCodeAt(0), 0xFEFF);
  assert.match(csv, /\r\npublic,'=cmd\(\),Table,1200,90112,2,\r\n$/);
  assert.equal(pure.qhRepFileName('pg main', 'orders/x', 'largest-tables'), 'queryhub-largest-tables-pg_main-orders_x.csv');
});

// ---------- API path and wiring ----------

test('catalogReport calls GET .../databases/{db}/reports/{name}', async () => {
  const win = bareWindow();
  const urls = [];
  win.fetch = async (url, o) => { urls.push([url, (o && o.method) || 'GET']); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; };
  const api = loadInto(win, 'qh-api.jsx').qhApi;
  await api.catalogReport('prod main', 'orders/x', 'schema-summary');
  assert.deepEqual(urls, [['/api/connections/prod%20main/databases/orders%2Fx/reports/schema-summary', 'GET']]);
});

test('the tree menu, the app tab, the mock and both loaders are wired', () => {
  const panels = web('qh-panels.jsx');
  assert.match(panels, /onOpenReports\(menu\.c, menu\.db\)/);
  assert.match(panels, /<SchemaTree [^>]*onOpenReports=\{onOpenReports\}/);
  const app = web('qh-app.jsx');
  assert.match(app, /onScriptCreate=\{scriptCreate\} onOpenReports=\{openReports\}/);
  assert.match(app, /isReports \? \(\s*<DbReports key=\{tab\.id\} conn=\{tab\.conn\} db=\{tab\.db\}/);
  assert.match(app, /kind: 'reports'/);
  assert.match(web('qh-api-mock.jsx'), /\n  catalogReport: \(conn, dbn, name\) =>/);
  assert.match(web('QueryHub.html'), /<script type="text\/babel" src="qh-admin-sessions\.jsx"><\/script>\n<script type="text\/babel" src="qh-reports\.jsx"><\/script>/);
  assert.match(web('app/src/main.jsx'), /import '\.\/qh-reports\.jsx';/);
  assert.ok(existsSync(resolve(HERE, '..', 'src', 'qh-reports.jsx')), 'app/src/qh-reports.jsx symlink is missing: the build would leave DbReports out');
});

// ---------- mounted ----------

function mount(props, api) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage', 'location', 'history']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  win.qhApi = api;
  loadInto(win, 'qh-data.jsx', 'qh-table.jsx', 'qh-reports.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.DbReports, { conn: 'pg-main', db: 'orders', label: 'pg-main/orders', ...props })));
  const doc = win.document;
  const all = (sel) => [...doc.querySelectorAll(sel)];
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const pick = async (id) => {
    const sel = doc.querySelector('select[aria-label="Report"]');
    sel.value = id;
    React.act(() => sel.dispatchEvent(new win.Event('change', { bubbles: true })));
    await flush();
  };
  const names = (col = 1) => all('tr.qh-rep-row').map(r => r.querySelectorAll('td')[col].textContent);
  return { doc, all, flush, click, pick, names };
}

const apiFor = (calls, byReport) => ({
  catalogReport: (conn, db, name) => {
    calls.push([conn, db, name]);
    const r = byReport[name];
    return r instanceof Error ? Promise.reject(r) : Promise.resolve(r);
  },
});

test('the picker loads each report, the table sorts and the snapshot line shows', opts, async () => {
  const calls = [];
  const m = mount({}, apiFor(calls, { 'largest-tables': answer('largest-tables', TABLES), 'largest-indexes': answer('largest-indexes', INDEXES) }));
  assert.deepEqual(m.all('select[aria-label="Report"] option').map(o => o.textContent), ['Largest tables', 'Indexes', 'Schema summary']);
  await m.flush();
  assert.deepEqual(calls, [['pg-main', 'orders', 'largest-tables']]);
  assert.match(m.doc.querySelector('.qh-rep-snap').textContent, /^Snapshot at \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.match(m.doc.querySelector('.qh-aview-title').textContent, /Reports · pg-main\/orders/);
  assert.deepEqual(m.names(), ['events', 'orders', 'staging']);
  assert.equal(m.all('tr.qh-rep-row')[0].querySelectorAll('td')[4].textContent, '4 MB');
  assert.equal(m.all('tr.qh-rep-row')[2].querySelectorAll('td')[4].textContent, '—', 'an unknown size shows a dash');

  const sortBy = (label) => m.click(m.all('.qh-st-sort').find(b => b.textContent === label));
  sortBy('Total size');
  assert.deepEqual(m.names(), ['events', 'orders', 'staging'], 'a number sorts largest first');
  sortBy('Total size');
  assert.deepEqual(m.names(), ['orders', 'events', 'staging'], 'the other way, the unknown size stays last');

  await m.pick('largest-indexes');
  assert.deepEqual(calls.map(c => c[2]), ['largest-tables', 'largest-indexes']);
  assert.deepEqual(m.names(2), ['events_pkey', 'orders_user_idx']);
  assert.equal(m.doc.querySelector('.qh-rep-notes').textContent, NO_INDEX_SIZE);
  assert.equal(m.all('.qh-st-sort').some(b => b.textContent === 'Rows (estimate)'), false, 'the columns of the last report are gone');
});

test('an engine without sizes shows the note and empty size cells', opts, async () => {
  const rows = TABLES.map(t => ({ ...t, bytes: null }));
  const m = mount({}, apiFor([], { 'largest-tables': answer('largest-tables', rows, { engine: 'clickhouse', sizes: false, notes: [NO_SIZES] }) }));
  await m.flush();
  assert.equal(m.doc.querySelector('.qh-rep-notes').textContent, NO_SIZES);
  assert.deepEqual(m.all('tr.qh-rep-row').map(r => r.querySelectorAll('td')[4].textContent), ['—', '—', '—']);
});

test('an empty catalog and a cut list say so', opts, async () => {
  const m = mount({}, apiFor([], {
    'largest-tables': answer('largest-tables', [], { snapshotAt: null }),
    'schema-summary': answer('schema-summary', [{ schema: 'public', tables: 2, views: 1, functions: 3, bytes: 1024, rows: 10 }], { total: 900, truncated: true }),
  }));
  await m.flush();
  assert.equal(m.doc.querySelector('.qh-rep-empty').textContent, 'The catalog has no snapshot of this database yet. The hourly sync adds it.');
  assert.equal(m.doc.querySelector('.qh-rep-snap').textContent, 'The catalog has no snapshot of this database yet.');
  assert.equal(m.all('table.qh-rep-table').length, 0);
  await m.pick('schema-summary');
  assert.equal(m.doc.querySelector('.qh-rep-cut').textContent, 'Showing the first 1 of 900 rows.');
  assert.deepEqual(m.names(0), ['public']);
});

test('a refused read names the cause and offers a retry', opts, async () => {
  const calls = [];
  const m = mount({}, apiFor(calls, { 'largest-tables': Object.assign(new Error('no'), { status: 404 }) }));
  await m.flush();
  assert.match(m.doc.querySelector('[role="alert"]').textContent, /You have no grant for this database, or the database is gone\./);
  m.click(m.all('button').find(b => b.textContent === 'Try again'));
  await m.flush();
  assert.equal(calls.length, 2);
});
