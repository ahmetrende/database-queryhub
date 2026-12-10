// Sequences, triggers, types and partitions in the schema tree (row 2.10, gap A2).
//
//   * Under a database, after Procedures: "Sequences", "Triggers" and "Types",
//     each with its count. A folder with nothing in it is not drawn.
//   * The rows come from GET .../objects, kept as `objects` on the schema
//     cache entry. An engine without the scans gets no folder.
//   * A partitioned table shows a "Partitions" folder after Indexes, with the
//     count from /schema. A nested partition opens to its own children.
//   * The tree filter and "Group by schema" work on the new folders.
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

const W = loadInto(bareWindow(), 'qh-data.jsx');
const PG = { engine: 'PostgreSQL 16' };
const MS = { engine: 'SQL Server 2022' };

const OBJECTS = {
  sequences: [
    { s: 'public', n: 'orders_id_seq', type: 'bigint', start: '1', inc: '1', min: '1', max: '99', cycle: false },
    { s: 'sales', n: 'invoice_no', type: 'integer', start: '1000', inc: '5', min: '1000', max: '9999', cycle: true },
    { s: 'pg_catalog', n: 'sys_seq', type: 'bigint' },
  ],
  triggers: [
    { s: 'public', n: 'TrgAudit', table: 'orders', timing: 'AFTER', events: 'INSERT OR UPDATE', enabled: true, level: 'row', fn: 'audit.log_change' },
    { s: 'sales', n: 'trg_touch', table: 'invoices', timing: 'BEFORE', events: 'UPDATE', enabled: false, level: 'statement', fn: null },
  ],
  types: [],
  partitions: [
    { ps: 'public', pt: 'events', s: 'public', n: 'events_2026', num: null, bound: "FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')", rows: 1800, bytes: 3 * 1024 * 1024, sub: true },
    { ps: 'public', pt: 'events', s: 'public', n: 'events_default', num: null, bound: 'DEFAULT', rows: 2, bytes: 8192, sub: false },
    { ps: 'public', pt: 'events_2026', s: 'public', n: 'events_2026_h1', num: null, bound: 'FOR VALUES FROM (1) TO (2)', rows: 900, bytes: null, sub: false },
  ],
  truncated: {},
};
const SCH = { objects: OBJECTS, views: [], tables: {} };

// ---------- the pure helpers in qh-data.jsx ----------

test('qhTreeObjects lists each kind and hides system schemas until asked', () => {
  const o = W.qhTreeObjects(PG, SCH, false);
  assert.deepEqual(o.sequences.map(r => r.n), ['orders_id_seq', 'invoice_no']);
  assert.deepEqual(o.triggers.map(r => r.n), ['TrgAudit', 'trg_touch']);
  assert.deepEqual(o.types, []);
  assert.deepEqual(W.qhTreeObjects(PG, SCH, true).sequences.map(r => r.n), ['orders_id_seq', 'invoice_no', 'sys_seq']);
  const none = W.qhTreeObjects(PG, { tables: {} }, false);
  assert.deepEqual([none.sequences.length, none.triggers.length, none.types.length], [0, 0, 0], 'a schema without objects');
  assert.equal(W.qhTreeObjects(PG, null, false).sequences.length, 0, 'a database not loaded yet');
});

test('labels and hover texts say the kind and the definition', () => {
  assert.equal(W.qhObjectLabel('triggers', OBJECTS.triggers[0]), 'TrgAudit on public.orders');
  assert.equal(W.qhObjectLabel('triggers', OBJECTS.triggers[0], true), 'TrgAudit on orders');
  assert.equal(W.qhObjectLabel('triggers', { s: '', n: 'ddl_guard', table: null }), 'ddl_guard (database)');
  assert.equal(W.qhObjectTitle('sequences', OBJECTS.sequences[1]),
    'sales.invoice_no\nSequence · integer\nStart 1000, increment 5\nMin 1000, max 9999, cycles');
  assert.equal(W.qhObjectTitle('triggers', OBJECTS.triggers[1]),
    'trg_touch on sales.invoices\nTrigger · BEFORE UPDATE\nDisabled');
  assert.equal(W.qhObjectTitle('types', { s: 'public', n: 'status', kind: 'enum', summary: "'a', 'b'" }),
    "public.status\nEnum type\n'a', 'b'");
});

test('a PostgreSQL trigger name stays bare; a SQL Server one is qualified and scriptable', () => {
  const db = { id: 'shop', name: 'shop' };
  assert.equal(W.qhObjectName(PG, db, 'triggers', OBJECTS.triggers[0]), '"TrgAudit"');
  assert.equal(W.qhObjectScriptable(PG, 'triggers', OBJECTS.triggers[0]), false, 'pg_ddl.py does not script triggers');
  const ms = { s: 'dbo', n: 'trg_Log', table: 'AuditLog' };
  assert.equal(W.qhObjectScriptable(MS, 'triggers', ms), true);
  assert.equal(W.qhObjectScriptable(MS, 'triggers', { s: '', n: 'ddl_guard', table: null }), false, 'no ddl for a database trigger');
  assert.equal(W.qhObjectScriptable(MS, 'sequences', { s: 'dbo', n: 'S' }), false);
});

test('partitions of one parent, with labels for both engines', () => {
  assert.deepEqual(W.qhPartitionsOf(SCH, 'public', 'events').map(p => p.n), ['events_2026', 'events_default']);
  assert.deepEqual(W.qhPartitionsOf(SCH, 'public', 'events_2026').map(p => p.n), ['events_2026_h1']);
  assert.deepEqual(W.qhPartitionsOf(SCH, 'other', 'events'), [], 'the schema is part of the key');
  assert.equal(W.qhPartitionLabel({ ps: 'dbo', pt: 'Fact', s: 'dbo', n: '3', num: 3 }), 'Partition 3');
  assert.equal(W.qhPartitionLabel({ ps: 'public', pt: 'e', s: 'archive', n: 'e_old', num: null }), 'archive.e_old');
  assert.equal(W.qhPartitionTitle(OBJECTS.partitions[0]),
    "events_2026\nPartition of public.events, partitioned itself\nFOR VALUES FROM ('2026-01-01') TO ('2027-01-01')\n~1.8k rows · 3 MB");
});

test('the tree filter finds a sequence or a trigger in a loaded database', () => {
  const conns = [{ id: 'srv-alpha', name: 'srv-alpha', engine: 'PostgreSQL 16',
    databases: [{ id: 'shop', name: 'shop', tier: 'RO', tables: [] }] }];
  const fx = W.qhTreeFilter(conns, 'invoice_n', { schemaCache: { 'srv-alpha/shop': SCH } });
  assert.equal(fx.n, 1);
  assert.ok(fx.show.has('srv-alpha/shop/sq/sales.invoice_no'));
  assert.equal(fx.open['srv-alpha/shop/sq'], true);
  assert.equal(fx.open[W.qhTreeSchemaId('srv-alpha/shop', '/sq', 'sales')], true);
  const tg = W.qhTreeFilter(conns, 'trgaudit', { schemaCache: { 'srv-alpha/shop': SCH } });
  assert.ok(tg.show.has('srv-alpha/shop/tg/public.orders.TrgAudit'), 'a trigger id carries its table');
  assert.equal(W.qhTreeFilter(conns, 'invoice_n', { schemaCache: {} }).n, 0, 'nothing loaded, nothing found');
});

// ---------- the tree, mounted ----------

const CONNS = [
  { id: 'srv-alpha', name: 'srv-alpha', engine: 'PostgreSQL 16', env: 'production', host: 'srv-alpha.example.internal', port: 5432,
    databases: [
      { id: 'shop', name: 'shop', tier: 'RO', tables: ['events', 'orders'],
        tableRefs: [{ s: 'public', n: 'events', k: 'partitioned' }, { s: 'public', n: 'orders', k: 'table' }] },
      { id: 'audit', name: 'audit', tier: 'RO', tables: [] },
    ] },
  { id: 'srv-click', name: 'srv-click', engine: 'ClickHouse 24.8', env: 'production', host: 'srv-click.example.internal', port: 9440,
    databases: [{ id: 'events', name: 'events', tier: 'RO', tables: [] }] },
];
const tbl = (name, extra) => ({ schema: 'public', columns: [], indexes: [], approxRows: 5, ...extra });
const CACHE = {
  'srv-alpha/shop': { views: [], objects: OBJECTS, tables: {
    'public.events': tbl('events', { partitionCount: 2, partitionKey: 'RANGE (created_at)' }), events: tbl('events', { partitionCount: 2, partitionKey: 'RANGE (created_at)' }),
    'public.orders': tbl('orders'), orders: tbl('orders') } },
  'srv-alpha/audit': { views: [], tables: {}, objects: { sequences: [], triggers: [], types: [], partitions: [], truncated: {} } },
  'srv-click/events': { views: [], tables: {}, objects: { sequences: [], triggers: [], types: [], partitions: [], truncated: {} } },
};

function mount(groupBy) {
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
  win.localStorage.setItem('qh.treegroup.v1', groupBy ? '1' : '0');
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx');
  const calls = { insert: [], script: [] };
  const noop = () => {};
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.Sidebar, {
    mode: 'conns', setMode: noop, conns: CONNS, connsLoading: false, schemaCache: CACHE, onLoadSchema: noop, onLoadRoles: noop, rolesCache: {},
    active: { conn: 'srv-alpha', db: 'shop' }, onPick: noop, bindOnClick: false, saved: [], onLoadSaved: noop, onDeleteSaved: noop,
    sessions: [], scheduled: [], history: [], onLoadHistory: noop, onNewQuery: noop, onNewTab: noop, onOpenTable: noop,
    onRequestEndpoint: noop, onRequestAuto: noop, onToast: noop, canRefresh: false, isSuper: false,
    onRefreshSchema: noop, onReloadCatalog: noop, hiddenDbs: [], onToggleHiddenDb: noop,
    onInsertText: (t) => calls.insert.push(t),
    onScriptCreate: (c, db, name) => calls.script.push([c.id, db.id, name]) })));
  const doc = win.document;
  const fire = (el, type) => React.act(() => el.dispatchEvent(new win.MouseEvent(type, { bubbles: true, clientX: 20, clientY: 20 })));
  const node = (id) => doc.querySelector('[data-node="' + id + '"]');
  const label = (id) => node(id).querySelector('.qh-tr-label').textContent;
  const count = (id) => node(id).querySelector('.qh-tr-count').textContent;
  const button = (re) => [...doc.querySelectorAll('button')].find(b => re.test(b.textContent));
  for (const name of ['srv-alpha', 'srv-click']) {
    fire([...doc.querySelectorAll('.qh-tr')].find(e => !e.getAttribute('data-node') && e.textContent.includes(name)), 'click');
  }
  for (const id of ['srv-alpha/shop', 'srv-alpha/audit', 'srv-click/events']) fire(node(id), 'click');
  return { doc, fire, node, label, count, button, calls };
}

test('the folders come after the tables with counts; an empty folder is not drawn', opts, () => {
  const ui = mount(false);
  assert.equal(ui.label('srv-alpha/shop/sq'), 'Sequences');
  assert.equal(ui.count('srv-alpha/shop/sq'), '2', 'the pg_catalog sequence is hidden without "Show system objects"');
  assert.equal(ui.label('srv-alpha/shop/tg'), 'Triggers');
  assert.equal(ui.count('srv-alpha/shop/tg'), '2');
  assert.equal(ui.node('srv-alpha/shop/ty'), null, 'no type, no Types folder');
  const rows = [...ui.doc.querySelectorAll('[data-node^="srv-alpha/shop/"]')].map(e => e.getAttribute('data-node'))
    .filter(id => /^srv-alpha\/shop\/(sq|tg|ty)$/.test(id));
  assert.deepEqual(rows, ['srv-alpha/shop/sq', 'srv-alpha/shop/tg']);
  for (const b of ['sq', 'tg', 'ty']) {
    assert.equal(ui.node('srv-alpha/audit/' + b), null, 'empty lists draw nothing');
    assert.equal(ui.node('srv-click/events/' + b), null, 'an engine without the scans draws nothing');
  }
});

test('a row hovers its definition, drags its name and inserts it on double-click', opts, () => {
  const ui = mount(false);
  ui.fire(ui.node('srv-alpha/shop/tg'), 'click');
  const id = 'srv-alpha/shop/tg/public.orders.TrgAudit';
  assert.equal(ui.label(id), 'TrgAudit on public.orders');
  assert.equal(ui.node(id).getAttribute('data-tip'), 'TrgAudit on public.orders\nTrigger · AFTER INSERT OR UPDATE, for each row\nRuns audit.log_change()');
  assert.equal(ui.node(id).getAttribute('draggable'), 'true');
  ui.fire(ui.node(id), 'dblclick');
  assert.deepEqual(ui.calls.insert, ['"TrgAudit"']);
  ui.fire(ui.node(id), 'contextmenu');
  assert.equal(ui.doc.querySelector('.qh-ctx-title').textContent, 'TrgAudit on public.orders');
  assert.equal(ui.button(/^Script as CREATE$/), undefined, 'the ddl route cannot script a PostgreSQL trigger');
  assert.ok(ui.button(/^Copy name$/));
});

test('a partitioned table has a Partitions folder; a nested partition opens', opts, () => {
  const ui = mount(false);
  // The Tables folder row has no node id. The first one is shop's.
  ui.fire([...ui.doc.querySelectorAll('.qh-tr')].find(e => {
    const l = e.querySelector('.qh-tr-label');
    return l && l.textContent === 'Tables';
  }), 'click');
  ui.fire(ui.node('srv-alpha/shop/t/public.events'), 'click');
  ui.fire(ui.node('srv-alpha/shop/t/public.orders'), 'click');
  assert.equal(ui.node('srv-alpha/shop/t/public.orders/p'), null, 'a plain table has no Partitions folder');
  const pid = 'srv-alpha/shop/t/public.events/p';
  assert.equal(ui.label(pid), 'Partitions');
  assert.equal(ui.count(pid), '2');
  assert.equal(ui.node(pid).getAttribute('data-tip'), 'Partitions\nRANGE (created_at)');
  ui.fire(ui.node(pid), 'click');
  const child = pid + '/public.events_2026';
  assert.equal(ui.label(child), 'events_2026');
  assert.match(ui.node(child).textContent, /FOR VALUES FROM \('2026-01-01'\)/);
  assert.equal(ui.node(child + '/public.events_2026_h1'), null, 'closed until clicked');
  ui.fire(ui.node(child), 'click');
  assert.equal(ui.label(child + '/public.events_2026_h1'), 'events_2026_h1');
  assert.equal(ui.node(pid + '/public.events_default').getAttribute('aria-expanded'), null, 'a leaf does not expand');
  ui.fire(ui.node(pid + '/public.events_default'), 'contextmenu');
  ui.fire(ui.button(/^Script as CREATE$/), 'click');
  assert.deepEqual(ui.calls.script, [['srv-alpha', 'shop', 'public.events_default']]);
  ui.fire(ui.node(pid + '/public.events_default'), 'dblclick');
  assert.deepEqual(ui.calls.insert, ['public.events_default'], 'a partition inserts its qualified name');
});

test('"Group by schema" puts the new folders in schema groups', opts, () => {
  const ui = mount(true);
  ui.fire(ui.node('srv-alpha/shop/sq'), 'click');
  const pub = 'srv-alpha/shop/sq/schema:public';
  const sales = 'srv-alpha/shop/sq/schema:sales';
  assert.equal(ui.label(pub), 'public');
  assert.equal(ui.label(sales), 'sales');
  assert.equal(ui.count(sales), '1');
  ui.fire(ui.node(sales), 'click');
  assert.equal(ui.label('srv-alpha/shop/sq/sales.invoice_no'), 'invoice_no', 'the group row names the schema');
  ui.fire(ui.node('srv-alpha/shop/tg'), 'click');
  ui.fire(ui.node('srv-alpha/shop/tg/schema:public'), 'click');
  assert.equal(ui.label('srv-alpha/shop/tg/public.orders.TrgAudit'), 'TrgAudit on orders');
});

test('the app loads the objects beside the schema and the mock answers them', () => {
  const { readFileSync } = require_('node:fs');
  const { resolve, dirname } = require_('node:path');
  const here = dirname(new URL(import.meta.url).pathname);
  const read = (f) => readFileSync(resolve(here, '..', '..', f), 'utf8');
  assert.match(read('qh-app.jsx'), /Promise\.all\(\[qhApi\.schema\(connId, dbId\), objReq\]\)/);
  assert.match(read('qh-api.jsx'), /\/objects'\)/);
  assert.match(read('qh-api-mock.jsx'), /objects: \(conn, dbn\) => mockDelay/);
});
