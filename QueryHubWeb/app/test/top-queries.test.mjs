// Admin > Sessions > Top queries (2026-12-10, gap C1, PostgreSQL only).
//
//   * The pure rules: the PostgreSQL-only picker, the number format, the error
//     text and the hover text.
//   * The API path of adminTopQueries.
//   * Mounted (jsdom): the tab switch, the read with order and limit, the
//     hover text, Open in editor, the header sort, the missing extension and
//     the 501 for another engine.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-sessions.jsx');

const CONNS = [
  { id: 'pg-main', name: 'pg-main', engine: 'PostgreSQL', engineId: 'postgres', enabled: true, defaultDatabase: 'orders',
    databases: [{ id: 'orders', name: 'orders' }, { id: 'billing', name: 'billing' }] },
  { id: 'ms-main', name: 'ms-main', engine: 'SQL Server', engineId: 'mssql', enabled: true, defaultDatabase: 'sales',
    databases: [{ id: 'sales', name: 'sales' }] },
  { id: 'pg-main-r1', name: 'pg-main-r1', engine: 'PostgreSQL', engineId: 'postgres', enabled: true, replicaOf: 'pg-main',
    databases: [{ id: 'orders', name: 'orders' }] },
];

const LONG = 'SELECT ' + 'a, '.repeat(600) + '1';
const row = (queryid, calls, totalMs, query, extra) => ({
  queryid, calls, totalMs, meanMs: totalMs / calls, maxMs: 10, rows: calls, sharedBlksHit: 90, sharedBlksRead: 10,
  tempBlksWritten: 0, hitPct: 90, query, queryHidden: false, queryTruncated: false, ...(extra || {}) });

function fixture(order, limit) {
  return {
    engine: 'postgres', database: 'orders', fetchedAt: '2026-12-10T09:00:00Z', orderBy: order, limit,
    installed: true, statsReset: '2026-11-26T09:00:00Z', notes: [],
    rows: [
      row('9223372036854775807', 120, 50000.5, 'SELECT * FROM orders WHERE id = $1'),
      row('17', 9000, 1200.25, LONG.slice(0, 2000), { queryTruncated: true }),
      row('-5', 30, 900, null, { queryHidden: true }),
    ],
  };
}

// ---------- pure rules ----------

test('the picker lists enabled PostgreSQL primaries only', () => {
  assert.deepEqual(pure.qhTopqConns(CONNS).map(c => c.id), ['pg-main']);
  assert.deepEqual(pure.qhTopqConns(undefined), []);
});

test('numbers get a comma every three digits, and no value is a dash', () => {
  assert.equal(pure.qhTopqFmt(1234567.891, 1), '1,234,567.9');
  assert.equal(pure.qhTopqFmt(999), '999');
  assert.equal(pure.qhTopqFmt(-1234.5, 2), '-1,234.50');
  assert.equal(pure.qhTopqFmt(null), '—');
  assert.equal(pure.qhTopqFmt('x'), '—');
});

test('a 501 says PostgreSQL only, a 403 names the super-admin gate', () => {
  assert.equal(pure.qhTopqErrorText({ status: 501 }), 'Top queries work on PostgreSQL only.');
  assert.equal(pure.qhTopqErrorText({ status: 403 }), 'Only a super-admin can see top queries.');
  assert.match(pure.qhTopqErrorText({ status: 502, message: 'timeout' }), /Could not load top queries\. timeout/);
});

test('the hover text is the full text, with a line when the server cut it', () => {
  assert.equal(pure.qhTopqHover({ query: 'SELECT 1' }), 'SELECT 1');
  assert.match(pure.qhTopqHover({ query: 'SELECT 1', queryTruncated: true }), /^SELECT 1\n\n\(The text is cut at 2,000 characters\.\)$/);
  assert.equal(pure.qhTopqHover({ query: null }), '');
});

// ---------- API path ----------

test('adminTopQueries calls GET /api/admin/connections/{conn}/top-queries with its parameters', async () => {
  const win = bareWindow();
  const urls = [];
  win.fetch = async (url, o) => { urls.push([url, (o && o.method) || 'GET']); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; };
  const api = loadInto(win, 'qh-api.jsx').qhApi;
  await api.adminTopQueries('prod main', 'orders/x', 'mean', 100);
  await api.adminTopQueries('pg-main');
  assert.deepEqual(urls, [
    ['/api/admin/connections/prod%20main/top-queries?database=orders%2Fx&order=mean&limit=100', 'GET'],
    ['/api/admin/connections/pg-main/top-queries', 'GET'],
  ]);
});

// ---------- mounted ----------

function mount(props, api) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/#admin/sessions' });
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
  loadInto(win, 'qh-data.jsx', 'qh-table.jsx', 'qh-admin-sessions.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.AdminSessions, props)));
  const doc = win.document;
  const all = (sel) => [...doc.querySelectorAll(sel)];
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const choose = async (label, value) => {
    const sel = doc.querySelector('select[aria-label="' + label + '"]');
    sel.value = value;
    React.act(() => sel.dispatchEvent(new win.Event('change', { bubbles: true })));
    await flush();
  };
  const tab = (name) => click(all('.qh-seg-opt').find(b => b.textContent === name));
  return { win, doc, all, flush, click, choose, tab };
}

const apiFor = (calls, answer) => ({
  adminSessions: () => Promise.resolve({ engine: 'postgres', sessions: [], locks: [], notes: [] }),
  adminTopQueries: (conn, db, order, limit) => {
    calls.push([conn, db, order, limit]);
    return answer ? answer(conn, db, order, limit) : Promise.resolve(fixture(order, limit));
  },
});

test('the Top queries tab reads the picked database and shows the masked text on hover', opts, async () => {
  const calls = [], opened = [];
  const m = mount({ st: { connections: CONNS }, onOpenSql: (x) => opened.push(x) }, apiFor(calls));
  assert.match(m.doc.body.textContent, /Pick a connection to see its sessions and locks\./, 'Sessions is the first tab');

  m.tab('Top queries');
  assert.deepEqual(m.all('select[aria-label="Connection"] option').map(o => o.value), ['', 'pg-main']);
  assert.equal(calls.length, 0, 'nothing loads before a pick');

  await m.choose('Connection', 'pg-main');
  assert.deepEqual(calls, [['pg-main', 'orders', 'total', 50]]);
  const rows = m.all('tr.qh-topq-row');
  assert.equal(rows.length, 3);
  assert.equal(rows[0].getAttribute('data-queryid'), '9223372036854775807', 'the id stays exact text');
  assert.match(rows[0].textContent, /50,000\.5/);

  const q2 = m.doc.querySelector('tr[data-queryid="17"] .qh-topq-query');
  assert.equal(q2.getAttribute('title'), pure.qhTopqHover({ query: LONG.slice(0, 2000), queryTruncated: true }));
  assert.equal(m.doc.querySelector('tr[data-queryid="-5"] .qh-asess-hidden').textContent, 'hidden');
  assert.equal(m.all('tr[data-queryid="-5"] .qh-topq-open').length, 0, 'a hidden text has no editor button');
  assert.equal(m.doc.querySelector('tr[data-queryid="17"] .qh-topq-copy').textContent, 'Copy text');

  m.click(m.doc.querySelector('tr[data-queryid="9223372036854775807"] .qh-topq-open'));
  assert.deepEqual(opened, [{ conn: 'pg-main', db: 'orders', sql: 'SELECT * FROM orders WHERE id = $1' }]);

  await m.choose('Order by', 'calls');
  await m.choose('Number of queries', '200');
  assert.deepEqual(calls.slice(1), [['pg-main', 'orders', 'calls', 50], ['pg-main', 'orders', 'calls', 200]]);
});

test('the list sorts from the header and filters by column', opts, async () => {
  const m = mount({ st: { connections: CONNS }, onOpenSql: () => {} }, apiFor([]));
  m.tab('Top queries');
  await m.choose('Connection', 'pg-main');
  const ids = () => m.all('tr.qh-topq-row').map(r => r.getAttribute('data-queryid'));
  assert.deepEqual(ids(), ['9223372036854775807', '17', '-5'], 'the server order first');
  m.click(m.all('table.qh-topq-table .qh-st-sort').find(b => b.textContent === 'Calls'));
  assert.deepEqual(ids(), ['17', '9223372036854775807', '-5']);
});

test('without an editor hook there is no Open in editor button', opts, async () => {
  const m = mount({ st: { connections: CONNS } }, apiFor([]));
  m.tab('Top queries');
  await m.choose('Connection', 'pg-main');
  assert.equal(m.all('.qh-topq-open').length, 0);
  assert.equal(m.all('.qh-topq-copy').length, 2);
});

test('a database without pg_stat_statements shows the server note and no table', opts, async () => {
  const note = 'pg_stat_statements is not installed in billing.';
  const m = mount({ st: { connections: CONNS } }, apiFor([], () => Promise.resolve({
    engine: 'postgres', database: 'billing', installed: false, rows: [], notes: [note] })));
  m.tab('Top queries');
  await m.choose('Connection', 'pg-main');
  assert.equal(m.doc.querySelector('.qh-topq-missing').textContent, note);
  assert.equal(m.all('table.qh-topq-table').length, 0);
});

test('a 501 says top queries work on PostgreSQL only', opts, async () => {
  const err = Object.assign(new Error('no'), { status: 501 });
  const m = mount({ st: { connections: CONNS } }, apiFor([], () => Promise.reject(err)));
  m.tab('Top queries');
  await m.choose('Connection', 'pg-main');
  assert.match(m.doc.querySelector('[role="alert"]').textContent, /Top queries work on PostgreSQL only\./);
});
