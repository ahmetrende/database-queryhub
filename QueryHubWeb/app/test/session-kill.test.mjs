// Admin > Sessions: "Cancel query" and "End session" (2026-12-10, gap C8).
//
//   * The pure rules: the cancel statement, which rows get the actions, and the
//     query head of the confirmation.
//   * Mounted (jsdom): PostgreSQL rows get Cancel and End, SQL Server rows get
//     End (KILL), and the viewer's own connection gets none. The confirmation names
//     the pid, user, database, state, query and the exact SQL. Confirm opens one
//     editor tab with that SQL. Nothing runs from this screen.
//   * The app passes its tab opener to the admin panel.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const HERE = dirname(fileURLToPath(import.meta.url));
const web = (file) => readFileSync(resolve(HERE, '..', '..', file), 'utf8');

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-sessions.jsx');

const CONNS = [
  { id: 'pg-main', name: 'pg-main', engine: 'PostgreSQL', engineId: 'postgres', enabled: true, defaultDatabase: 'orders',
    databases: [{ id: 'orders', name: 'orders' }] },
  { id: 'ms-main', name: 'ms-main', engine: 'SQL Server', engineId: 'mssql', enabled: true, defaultDatabase: 'sales',
    databases: [{ id: 'sales', name: 'sales' }] },
];

const LONG = 'SELECT ' + 'x, '.repeat(200) + 'y FROM t;';

function fixture(engine) {
  const at = Date.parse('2026-12-10T10:00:00Z');
  const ago = (ms) => new Date(at - ms).toISOString();
  return {
    engine, database: engine === 'mssql' ? 'sales' : 'orders', fetchedAt: new Date(at).toISOString(),
    sessions: [
      { id: 4211, user: 'app_rw', app: 'orders-api', state: 'active', wait: 'Lock: transactionid',
        queryStarted: ago(125000), blockedBy: [4187], blocking: [], database: 'orders',
        query: "UPDATE orders SET status = '***' WHERE id = 81723;", queryHidden: false },
      { id: 4187, user: 'etl', app: 'nightly-load', state: 'idle in transaction', wait: null,
        queryStarted: ago(640000), blockedBy: [], blocking: [4211], database: 'orders', query: LONG, queryHidden: false },
      { id: 4350, user: 'rds_monitor', app: '', state: 'idle', wait: null,
        queryStarted: null, blockedBy: [], blocking: [], database: 'orders', query: null, queryHidden: true },
      { id: 4399, user: 'queryhub_ro', app: 'queryhub-session-viewer', state: 'idle', wait: null,
        queryStarted: ago(4000), blockedBy: [], blocking: [], database: 'orders', query: 'SELECT 1', queryHidden: false },
    ],
    locks: [],
    notes: [],
  };
}

// ---------- pure rules ----------

test('the cancel statement takes a whole number only', () => {
  assert.equal(pure.qhSessCancelSql(4211), 'SELECT pg_cancel_backend(4211);');
  assert.equal(pure.qhSessCancelSql('4211'), 'SELECT pg_cancel_backend(4211);');
  assert.equal(pure.qhSessCancelSql('1); DROP TABLE t; --'), null);
  assert.equal(pure.qhSessCancelSql(-3), null);
  assert.equal(pure.qhSessCancelSql(1.5), null);
});

test('the KILL statement takes a SQL Server session id only', () => {
  assert.equal(pure.qhSessKillSql(53), 'KILL 53;');
  assert.equal(pure.qhSessKillSql('53'), 'KILL 53;');
  assert.equal(pure.qhSessKillSql(32767), 'KILL 32767;');
  assert.equal(pure.qhSessKillSql(32768), null, 'above a smallint');
  assert.equal(pure.qhSessKillSql('53; DROP TABLE t'), null);
  assert.equal(pure.qhSessKillSql(0), null);
  assert.equal(pure.qhSessKillSql(-3), null);
  assert.equal(pure.qhSessKillSql(1.5), null);
});

test('a row gets the actions of its engine, and never the viewer connection', () => {
  const [busy, , , own] = fixture('postgres').sessions;
  assert.deepEqual(pure.qhSessActionsFor(busy, true), ['cancel', 'end']);
  assert.deepEqual(pure.qhSessActionsFor(busy, 'postgres'), ['cancel', 'end']);
  assert.deepEqual(pure.qhSessActionsFor(busy, 'mssql'), ['kill'], 'SQL Server: End only');
  assert.deepEqual(pure.qhSessActionsFor(busy, false), [], 'no engine, no action');
  assert.deepEqual(pure.qhSessActionsFor(busy, 'clickhouse'), [], 'an engine without actions');
  assert.deepEqual(pure.qhSessActionsFor(own, true), [], 'the session viewer itself');
  assert.deepEqual(pure.qhSessActionsFor(own, 'mssql'), [], 'the session viewer on SQL Server');
  assert.deepEqual(pure.qhSessActionsFor({ ...own, app: ' QueryHub-Session-Viewer ' }, true), []);
  assert.deepEqual(pure.qhSessActionsFor({ ...busy, id: 'abc' }, true), [], 'no SQL for a bad id');
  assert.deepEqual(pure.qhSessActionsFor({ ...busy, id: 40000 }, 'mssql'), [], 'not a SQL Server id');
});

test('the query head is the masked text, cut, and empty when hidden', () => {
  const [busy, long, hidden] = fixture('postgres').sessions;
  assert.equal(pure.qhSessQueryHead(busy), "UPDATE orders SET status = '***' WHERE id = 81723;");
  assert.equal(pure.qhSessQueryHead(long).length, 301);
  assert.ok(pure.qhSessQueryHead(long).endsWith('…'));
  assert.equal(pure.qhSessQueryHead(hidden), '');
  assert.equal(pure.qhSessQueryHead({ query: 'secret', queryHidden: true }), '');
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
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-table.jsx', 'qh-admin-sessions.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.AdminSessions, props)));
  const doc = win.document;
  const all = (sel) => [...doc.querySelectorAll(sel)];
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const pick = async (id) => {
    const sel = doc.querySelector('select[aria-label="Connection"]');
    sel.value = id;
    React.act(() => sel.dispatchEvent(new win.Event('change', { bubbles: true })));
    await flush();
  };
  const action = (pid, kind) => doc.querySelector('tr[data-session="' + pid + '"] .qh-asess-term[data-action="' + kind + '"]');
  const fact = (k) => doc.querySelector('[role="dialog"] [data-fact="' + k + '"] .qh-asess-fact').textContent;
  return { win, doc, all, flush, click, pick, action, fact };
}

// Every API call is recorded. Only the session read exists, so a run, a submit
// or any other call fails the test with "not a function".
const apiFor = (calls) => ({
  adminSessions: (conn, db) => { calls.push(['adminSessions', conn, db]); return Promise.resolve(fixture(conn === 'ms-main' ? 'mssql' : 'postgres')); },
});

test('PostgreSQL: both actions on each row except the viewer connection', opts, async () => {
  const m = mount({ st: { connections: CONNS }, onOpenSql: () => {} }, apiFor([]));
  await m.pick('pg-main');
  const acts = (pid) => [...m.doc.querySelectorAll('tr[data-session="' + pid + '"] .qh-asess-term')].map(b => b.textContent);
  assert.deepEqual(acts(4211), ['Cancel query', 'End session']);
  assert.deepEqual(acts(4187), ['Cancel query', 'End session']);
  assert.deepEqual(acts(4350), ['Cancel query', 'End session'], 'a hidden query can still be ended');
  assert.deepEqual(acts(4399), [], 'the session viewer gets no action');
  assert.equal(m.doc.querySelector('[role="dialog"]'), null, 'no dialog before a click');
});

test('SQL Server: End session only, and the dialog opens KILL in one tab', opts, async () => {
  const calls = [], opened = [];
  const m = mount({ st: { connections: CONNS }, onOpenSql: (x) => opened.push(x) }, apiFor(calls));
  await m.pick('ms-main');
  assert.equal(m.all('tr.qh-asess-row').length, 4);
  const acts = (pid) => [...m.doc.querySelectorAll('tr[data-session="' + pid + '"] .qh-asess-term')].map(b => b.textContent);
  assert.deepEqual(acts(4211), ['End session']);
  assert.deepEqual(acts(4350), ['End session'], 'a hidden query can still be ended');
  assert.deepEqual(acts(4399), [], 'the session viewer gets no action');
  assert.doesNotMatch(m.doc.body.textContent, /Cancel query|pg_cancel_backend|pg_terminate_backend/);

  m.click(m.action(4211, 'kill'));
  const dlg = m.doc.querySelector('[role="dialog"]');
  assert.ok(dlg, 'the dialog opens');
  assert.equal(m.doc.querySelector('.qh-modal-title').textContent, 'End session 4211?');
  assert.match(dlg.textContent, /Session ID/);
  assert.equal(m.fact('pid'), '4211');
  assert.equal(dlg.querySelector('pre.qh-asess-sql').textContent, 'KILL 4211;');
  m.click(m.doc.querySelector('.qh-asess-go'));
  assert.deepEqual(opened, [{ conn: 'ms-main', db: 'sales', sql: 'KILL 4211;' }]);
  assert.equal(m.doc.querySelector('[role="dialog"]'), null, 'the dialog closes');
  assert.deepEqual(calls, [['adminSessions', 'ms-main', 'sales']], 'no call other than the one read');
});

test('Cancel query: the dialog shows the session and the exact SQL, Confirm opens one tab', opts, async () => {
  const calls = [], opened = [];
  const m = mount({ st: { connections: CONNS }, onOpenSql: (x) => opened.push(x) }, apiFor(calls));
  await m.pick('pg-main');
  m.click(m.action(4211, 'cancel'));
  const dlg = m.doc.querySelector('[role="dialog"]');
  assert.ok(dlg, 'the dialog opens');
  assert.deepEqual(opened, [], 'a click on the row opens nothing');
  assert.equal(m.doc.querySelector('.qh-modal-title').textContent, 'Cancel the query of session 4211?');
  assert.equal(m.fact('pid'), '4211');
  assert.equal(m.fact('user'), 'app_rw');
  assert.equal(m.fact('database'), 'orders');
  assert.equal(m.fact('state'), 'active');
  assert.equal(m.fact('query'), "UPDATE orders SET status = '***' WHERE id = 81723;", 'the masked text, as listed');
  assert.equal(dlg.querySelector('pre.qh-asess-sql').textContent, 'SELECT pg_cancel_backend(4211);');
  assert.match(dlg.textContent, /Nothing runs until you run it\./);

  m.click(m.doc.querySelector('.qh-asess-go'));
  assert.deepEqual(opened, [{ conn: 'pg-main', db: 'orders', sql: 'SELECT pg_cancel_backend(4211);' }]);
  assert.equal(m.doc.querySelector('[role="dialog"]'), null, 'the dialog closes');
  assert.deepEqual(calls, [['adminSessions', 'pg-main', 'orders']], 'no call other than the one read');
});

test('End session: the terminate SQL, a cut query head and a hidden query', opts, async () => {
  const opened = [];
  const m = mount({ st: { connections: CONNS }, onOpenSql: (x) => opened.push(x) }, apiFor([]));
  await m.pick('pg-main');
  m.click(m.action(4187, 'end'));
  assert.equal(m.doc.querySelector('.qh-modal-title').textContent, 'End session 4187?');
  assert.equal(m.fact('state'), 'idle in transaction');
  assert.equal(m.fact('query').length, 301, 'the head, not the whole query');
  assert.equal(m.doc.querySelector('pre.qh-asess-sql').textContent, 'SELECT pg_terminate_backend(4187);');
  m.click(m.all('[role="dialog"] button').find(b => b.textContent === 'Keep session'));
  assert.equal(m.doc.querySelector('[role="dialog"]'), null);
  assert.deepEqual(opened, [], 'Keep session opens nothing');

  m.click(m.action(4350, 'end'));
  assert.equal(m.fact('query'), 'hidden');
  m.click(m.doc.querySelector('.qh-asess-go'));
  assert.deepEqual(opened, [{ conn: 'pg-main', db: 'orders', sql: 'SELECT pg_terminate_backend(4350);' }]);
});

test('Escape closes the dialog and opens nothing', opts, async () => {
  const opened = [];
  const m = mount({ st: { connections: CONNS }, onOpenSql: (x) => opened.push(x) }, apiFor([]));
  await m.pick('pg-main');
  m.click(m.action(4211, 'end'));
  globalThis.React.act(() => m.doc.dispatchEvent(new m.win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(m.doc.querySelector('[role="dialog"]'), null);
  assert.deepEqual(opened, []);
});

// ---------- the app wiring ----------

test('the app gives the admin panel a tab opener that never runs', () => {
  const app = web('qh-app.jsx');
  assert.match(app, /<AdminPanel [^>]*onOpenSql=\{openAdminSql\}/);
  const start = app.indexOf('const openAdminSql');
  assert.ok(start > 0);
  const body = app.slice(start, app.indexOf('};', start));
  assert.match(body, /setView\('dev'\)/);
  assert.match(body, /freshTab\(\{[^}]*sql: o\.sql \+ '\\n', conn: o\.conn, db: o\.db/);
  assert.doesNotMatch(body, /\brun\w*\(|submit/i, 'the opener does not run or submit');
  assert.match(web('qh-admin.jsx'), /<AdminSessions st=\{st\} onOpenSql=\{onOpenSql\}/);
});
