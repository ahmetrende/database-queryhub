// Tree filter, schema groups and system objects (row 2.2, 2026-12-10).
//
//   * Text in the sidebar search narrows the tree to the servers, databases,
//     tables, views and routines that match. The path to a match opens. A
//     cleared search gives back the open state from before.
//   * "Group by schema" puts a schema row between a folder and its items.
//     The item label is then the bare name. Off by default, kept in storage.
//   * Tables and views in system schemas are hidden until "Show system
//     objects" is on. Kept in storage.
//   * The search dropdown works as before.
//
// jsdom rule: compare booleans or text, never pass a DOM node to assert.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const CONNS = [
  { id: 'srv-alpha', name: 'srv-alpha', engine: 'PostgreSQL 16', env: 'production', host: 'srv-alpha.example.internal', port: 5432,
    databases: [
      { id: 'shop', name: 'shop', tier: 'RW', tables: [],
        tableRefs: [
          { s: 'public', n: 'orders', k: 'table' },
          { s: 'sales', n: 'order_items', k: 'table' },
          { s: 'public', n: 'customers', k: 'table' },
          { s: 'pg_catalog', n: 'pg_class', k: 'table' },
          { s: 'sales', n: 'v_orders', k: 'view' },
          { s: 'information_schema', n: 'tables', k: 'view' },
        ],
        functionRefs: [{ s: 'sales', n: 'order_total', k: 'function', args: 'id bigint', ret: 'numeric' }] },
      { id: 'billing', name: 'billing', tier: 'RO', tables: [], tableRefs: [{ s: 'public', n: 'invoices', k: 'table' }] },
    ] },
  { id: 'srv-ms', name: 'srv-ms', engine: 'SQL Server 2022', env: 'production', host: 'srv-ms.example.internal', port: 1433,
    databases: [{ id: 'ledger', name: 'ledger', tier: 'RO', tables: [],
      tableRefs: [{ s: 'dbo', n: 'Entries', k: 'table' }, { s: 'sys', n: 'objects', k: 'view' }] }] },
];

// ---------- the pure helpers in qh-data.jsx ----------

const W = loadInto(bareWindow(), 'qh-data.jsx');
const PG = { engine: 'PostgreSQL 16' };
const MS = { engine: 'SQL Server 2022' };
const CH = { engine: 'ClickHouse 24.8' };

test('system schemas follow the engine', () => {
  assert.deepEqual(['pg_catalog', 'information_schema', 'pg_toast', 'pg_temp_3', 'pg_toast_temp_3', 'public', 'PG_CATALOG', 'sys']
    .map(s => W.qhIsSystemSchema(PG, s)), [true, true, true, true, true, false, false, false]);
  assert.deepEqual(['sys', 'INFORMATION_SCHEMA', 'information_schema', 'dbo']
    .map(s => W.qhIsSystemSchema(MS, s)), [true, true, true, false]);
  assert.deepEqual(['system', 'INFORMATION_SCHEMA', 'information_schema', 'events', 'sys']
    .map(s => W.qhIsSystemSchema(CH, s)), [true, true, true, false, false]);
  assert.equal(W.qhIsSystemSchema(PG, null), false);
});

test('the filter is off for an empty term', () => {
  assert.equal(W.qhTreeFilter(CONNS, ''), null);
  assert.equal(W.qhTreeFilter(CONNS, '   '), null);
});

test('an item match shows its server, database and row, and opens the path', () => {
  const fx = W.qhTreeFilter(CONNS, 'ORDER', {});
  const ids = [...fx.show].sort();
  assert.deepEqual(ids, [
    'srv-alpha', 'srv-alpha/shop',
    'srv-alpha/shop/fn/sales.order_total(id bigint)',
    'srv-alpha/shop/t/public.orders', 'srv-alpha/shop/t/sales.order_items',
    'srv-alpha/shop/v/sales.v_orders',
  ]);
  assert.equal(fx.n, 4);
  assert.equal(fx.whole.size, 0, 'an item match does not show the whole database');
  for (const id of ['srv-alpha', 'srv-alpha/shop', 'srv-alpha/shop/t', 'srv-alpha/shop/v', 'srv-alpha/shop/fn',
    'srv-alpha/shop/t/schema:public', 'srv-alpha/shop/t/schema:sales']) assert.equal(fx.open[id], true, id);
  assert.equal(fx.open['srv-alpha/billing'], undefined);
});

test('a database or server name match shows the whole subtree; a tier word matches tiers only', () => {
  const db = W.qhTreeFilter(CONNS, 'bill', {});
  assert.deepEqual([...db.whole], ['srv-alpha/billing']);
  assert.deepEqual(db.open, { 'srv-alpha': true });
  const srv = W.qhTreeFilter(CONNS, 'srv-ms', {});
  assert.deepEqual([...srv.whole], ['srv-ms']);
  const ro = W.qhTreeFilter(CONNS, 'ro', {});
  assert.deepEqual([...ro.whole].sort(), ['srv-alpha/billing', 'srv-ms/ledger'], 'no table named like ro shows');
});

test('a system table is found only when system objects show', () => {
  assert.equal(W.qhTreeFilter(CONNS, 'pg_class', {}).n, 0);
  assert.ok(W.qhTreeFilter(CONNS, 'pg_class', { showSys: true }).show.has('srv-alpha/shop/t/pg_catalog.pg_class'));
});

test('schema groups are sorted and keep the item order', () => {
  const g = W.qhGroupBySchema([{ s: 'sales', n: 'b' }, { s: 'public', n: 'z' }, { s: 'sales', n: 'a' }], r => r.s);
  assert.deepEqual(g.map(x => [x.schema, x.items.map(i => i.n)]), [['public', ['z']], ['sales', ['b', 'a']]]);
});

test('both options sync with the other UI preferences', () => {
  assert.ok(W.QH_PREFS_SYNC_KEYS.includes('qh.treegroup.v1'));
  assert.ok(W.QH_PREFS_SYNC_KEYS.includes('qh.treesys.v1'));
});

test('the mock has a database with two schemas', () => {
  const pay = W.QH_CONNECTIONS.find(c => c.id === 'prod-main').databases.find(d => d.id === 'payments');
  assert.ok(new Set(pay.tableRefs.filter(r => !W.qhIsSystemSchema(PG, r.s)).map(r => r.s)).size >= 2);
});

// ---------- the tree, mounted ----------

function mount(prep) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event', 'KeyboardEvent', 'MouseEvent',
                   'getComputedStyle', 'requestAnimationFrame', 'cancelAnimationFrame', 'localStorage', 'location', 'history']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  win.localStorage.setItem('qh.treeview.v1', 'servers');
  if (prep) prep(win);
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx');
  const calls = { open: [], newq: [] };
  const noop = () => {};
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.Sidebar, {
    mode: 'conns', setMode: noop, conns: CONNS, connsLoading: false, schemaCache: {}, onLoadSchema: noop, onLoadRoles: noop, rolesCache: {},
    active: { conn: 'srv-alpha', db: 'shop' }, onPick: noop, bindOnClick: false, saved: [], onLoadSaved: noop, onDeleteSaved: noop,
    sessions: [], scheduled: [], history: [], onLoadHistory: noop, onNewQuery: (c, db) => calls.newq.push([c.id, db.id]), onNewTab: noop,
    onOpenTable: (c, db, t) => calls.open.push([c.id, db.id, t]),
    onRequestEndpoint: noop, onRequestAuto: noop, onToast: noop, canRefresh: false, isSuper: false,
    onRefreshSchema: noop, onReloadCatalog: noop, hiddenDbs: [], onToggleHiddenDb: noop, onInsertText: noop })));
  const doc = win.document;
  const act = (fn) => React.act(fn);
  const fire = (el, type) => act(() => el.dispatchEvent(new win.MouseEvent(type, { bubbles: true, clientX: 20, clientY: 20 })));
  const byId = (id) => doc.querySelector('[data-node="' + id + '"]');
  // The Tables and Views folder rows carry no node id (tree-routines.test.mjs
  // pins that). `<db>/t` and `<db>/v` find the folder row by its label among
  // the rows under that database, and stop at the next row of the same level.
  const node = (id) => {
    const m = /^(.+)\/(t|v)$/.exec(id);
    if (!m) return byId(id);
    const db = byId(m[1]);
    if (!db) return null;
    const rows = [...doc.querySelectorAll('.qh-tr')];
    const lv = Number(db.getAttribute('aria-level'));
    const want = m[2] === 't' ? 'Tables' : 'Views';
    for (const r of rows.slice(rows.indexOf(db) + 1)) {
      if (Number(r.getAttribute('aria-level')) <= lv) return null;
      const l = r.querySelector('.qh-tr-label');
      if (Number(r.getAttribute('aria-level')) === lv + 1 && l && l.textContent === want) return r;
    }
    return null;
  };
  const label = (id) => node(id).querySelector('.qh-tr-label').textContent;
  const count = (id) => node(id).querySelector('.qh-tr-count').textContent;
  const level = (id) => Number(node(id).getAttribute('aria-level'));
  const server = (name) => [...doc.querySelectorAll('.qh-tr')].find(e => !e.getAttribute('data-node') && e.textContent.includes(name)) || null;
  const option = (name) => doc.querySelector('button[aria-label="' + name + '"]');
  const type = (text) => {
    const input = doc.querySelector('.qh-search-in');
    const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'value').set;
    act(() => { setter.call(input, text); input.dispatchEvent(new win.Event('input', { bubbles: true })); });
  };
  // Server rows start closed. Open both servers and the two PostgreSQL databases.
  fire(server('srv-alpha'), 'click');
  fire(server('srv-ms'), 'click');
  fire(node('srv-alpha/shop'), 'click');
  fire(node('srv-alpha/billing'), 'click');
  return { win, doc, fire, node, label, count, level, server, option, type, calls };
}

test('system tables and views are hidden until the option is on, and the option is kept', opts, () => {
  const ui = mount();
  assert.equal(ui.option('Show system objects').getAttribute('aria-pressed'), 'false');
  assert.equal(ui.count('srv-alpha/shop/t'), '3', 'pg_catalog.pg_class is not counted');
  assert.equal(ui.count('srv-alpha/shop/v'), '1', 'information_schema.tables is not counted');
  ui.fire(ui.node('srv-alpha/shop/t'), 'click');
  assert.equal(ui.node('srv-alpha/shop/t/pg_catalog.pg_class'), null);
  assert.ok(ui.node('srv-alpha/shop/t/public.orders'));
  ui.fire(ui.option('Show system objects'), 'click');
  assert.equal(ui.count('srv-alpha/shop/t'), '4');
  assert.equal(ui.count('srv-alpha/shop/v'), '2');
  assert.ok(ui.node('srv-alpha/shop/t/pg_catalog.pg_class'));
  assert.equal(ui.win.localStorage.getItem('qh.treesys.v1'), '1');
  const again = mount((win) => win.localStorage.setItem('qh.treesys.v1', '1'));
  assert.equal(again.count('srv-alpha/shop/t'), '4', 'a stored "1" shows them at start');
});

test('group by schema adds a schema row and drops the schema from the label', opts, () => {
  const ui = mount();
  ui.fire(ui.node('srv-alpha/shop/t'), 'click');
  assert.equal(ui.label('srv-alpha/shop/t/public.orders'), 'public.orders', 'off by default');
  assert.equal(ui.level('srv-alpha/shop/t/public.orders') - ui.level('srv-alpha/shop/t'), 1);
  assert.equal(ui.node('srv-alpha/shop/t/schema:public'), null);

  ui.fire(ui.option('Group by schema'), 'click');
  assert.equal(ui.win.localStorage.getItem('qh.treegroup.v1'), '1');
  assert.equal(ui.label('srv-alpha/shop/t/schema:public'), 'public');
  assert.equal(ui.count('srv-alpha/shop/t/schema:public'), '2');
  assert.equal(ui.label('srv-alpha/shop/t/schema:sales'), 'sales');
  assert.equal(ui.node('srv-alpha/shop/t/public.orders'), null, 'a schema row starts closed');
  ui.fire(ui.node('srv-alpha/shop/t/schema:public'), 'click');
  assert.equal(ui.label('srv-alpha/shop/t/public.orders'), 'orders');
  assert.equal(ui.level('srv-alpha/shop/t/public.orders') - ui.level('srv-alpha/shop/t'), 2);
  assert.equal(ui.node('srv-alpha/shop/t/public.orders').getAttribute('draggable'), 'true', 'the row still drags');
  ui.fire(ui.node('srv-alpha/shop/t/public.orders'), 'dblclick');
  assert.deepEqual(ui.calls.open, [['srv-alpha', 'shop', 'orders']], 'double-click still opens the table');
  ui.fire(ui.node('srv-alpha/shop/t/public.orders'), 'contextmenu');
  assert.ok(ui.doc.querySelector('.qh-ctxmenu'), 'the menu still opens');

  ui.fire(ui.node('srv-alpha/shop/fn'), 'click');
  ui.fire(ui.node('srv-alpha/shop/fn/schema:sales'), 'click');
  assert.equal(ui.label('srv-alpha/shop/fn/sales.order_total(id bigint)'), 'order_total(id bigint)');

  const again = mount((win) => win.localStorage.setItem('qh.treegroup.v1', '1'));
  again.fire(again.node('srv-alpha/shop/t'), 'click');
  assert.ok(again.node('srv-alpha/shop/t/schema:sales'), 'a stored "1" groups at start');
});

test('typing narrows the tree and opens the path; clearing gives back the old state', opts, () => {
  const ui = mount();
  assert.equal(ui.node('srv-alpha/shop/t/public.orders'), null, 'Tables starts closed');
  ui.type('order');
  assert.equal(ui.server('srv-ms'), null, 'a server without a match leaves the tree');
  assert.equal(ui.node('srv-alpha/billing'), null, 'a database without a match leaves the tree');
  assert.equal(ui.label('srv-alpha/shop/t/public.orders'), 'public.orders', 'the folder opened by itself');
  assert.ok(ui.node('srv-alpha/shop/t/sales.order_items'));
  assert.equal(ui.node('srv-alpha/shop/t/public.customers'), null, 'a table without a match is not drawn');
  assert.equal(ui.count('srv-alpha/shop/t'), '2');
  assert.ok(ui.node('srv-alpha/shop/v/sales.v_orders'));
  assert.ok(ui.node('srv-alpha/shop/fn/sales.order_total(id bigint)'));
  // The dropdown still lists the same matches.
  const opts_ = [...ui.doc.querySelectorAll('.qh-ac-opt')].map(b => b.textContent);
  assert.ok(opts_.some(t => t.includes('public.orders')), 'the dropdown has the table');

  ui.type('');
  assert.ok(ui.server('srv-ms'), 'the server is back');
  assert.ok(ui.node('srv-alpha/billing'), 'the database is back');
  assert.equal(ui.node('srv-alpha/shop/t/public.orders'), null, 'Tables is closed again, as before');
  assert.equal(ui.count('srv-alpha/shop/t'), '3');
});

test('with groups on, the filter opens the schema row too', opts, () => {
  const ui = mount((win) => win.localStorage.setItem('qh.treegroup.v1', '1'));
  ui.type('items');
  assert.equal(ui.label('srv-alpha/shop/t/sales.order_items'), 'order_items');
  assert.equal(ui.node('srv-alpha/shop/t/schema:public'), null, 'a schema without a match is not drawn');
});

test('a dropdown pick still opens the table and clears the filter', opts, () => {
  const ui = mount();
  ui.type('custom');
  const pick = [...ui.doc.querySelectorAll('.qh-ac-opt')].find(b => b.textContent.includes('public.customers'));
  assert.ok(pick);
  ui.fire(pick, 'mousedown');
  assert.deepEqual(ui.calls.open, [['srv-alpha', 'shop', 'customers']]);
  assert.equal(ui.doc.querySelector('.qh-search-in').value, '');
  assert.ok(ui.node('srv-alpha/billing'), 'the whole tree is back');
  assert.ok(ui.node('srv-alpha/shop/t/public.customers'), 'the pick opened its folder');
});
