// Functions and procedures in the schema tree (gap A2, part 1).
//
//   * Under a database, after Views: a "Functions" folder and a "Procedures"
//     folder, each with its count. Aggregate and window functions go under
//     Functions. A folder with nothing in it is not drawn.
//   * The rows come from `functionRefs` of GET /connections. A row label is
//     `schema.name(args)`. The hover text gives the kind and the return type.
//   * An engine without a routine scan (ClickHouse, Athena) gets no folder.
//   * A double-click inserts the qualified name at the caret. The menu offers
//     "Script as CREATE" through the same route as a table.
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

// ---------- the pure helpers in qh-data.jsx ----------

const W = loadInto(bareWindow(), 'qh-data.jsx');
const PG = { engine: 'PostgreSQL 16' };
const MS = { engine: 'SQL Server 2022' };
const CH = { engine: 'ClickHouse 24.8' };
const AT = { engine: 'Amazon Athena' };
const REFS = [
  { s: 'public', n: 'CalcTotal', k: 'function', args: 'p_id bigint', ret: 'numeric' },
  { s: 'sales', n: 'sum_paid', k: 'aggregate', args: 'numeric', ret: 'numeric' },
  { s: 'sales', n: 'rank_by_day', k: 'window', args: '', ret: 'bigint' },
  { s: 'ops', n: 'close_day', k: 'procedure', args: 'IN d date', ret: null },
];

test('procedures go to Procedures, every other kind to Functions', () => {
  const r = W.qhSplitRoutines(PG, { functionRefs: REFS });
  assert.deepEqual(r.functions.map(x => x.n), ['CalcTotal', 'sum_paid', 'rank_by_day']);
  assert.deepEqual(r.procedures.map(x => x.n), ['close_day']);
  const ms = W.qhSplitRoutines(MS, { functionRefs: [{ s: 'dbo', n: 'usp_Load', k: 'procedure', args: '@d date', ret: null }] });
  assert.deepEqual([ms.functions.length, ms.procedures.length], [0, 1], 'SQL Server has routines too');
});

test('an engine without a routine scan gets no routines, even from a payload that has some', () => {
  for (const conn of [CH, AT]) {
    const r = W.qhSplitRoutines(conn, { functionRefs: REFS });
    assert.deepEqual([r.functions.length, r.procedures.length], [0, 0], conn.engine);
  }
});

test('an older payload without functionRefs gives two empty lists', () => {
  assert.deepEqual(W.qhSplitRoutines(PG, {}), { functions: [], procedures: [] });
  assert.deepEqual(W.qhSplitRoutines(PG, { functionRefs: [null, { s: 'x' }] }), { functions: [], procedures: [] });
});

test('the label is schema.name(args) and the hover gives the kind and the return type', () => {
  assert.equal(W.qhRoutineLabel(REFS[0]), 'public.CalcTotal(p_id bigint)');
  assert.equal(W.qhRoutineLabel({ s: 'sales', n: 'rank_by_day', args: null }), 'sales.rank_by_day()');
  assert.equal(W.qhRoutineTitle(REFS[0]), 'public.CalcTotal(p_id bigint)\nFunction\nReturns numeric');
  assert.equal(W.qhRoutineTitle(REFS[1]), 'sales.sum_paid(numeric)\nAggregate function\nReturns numeric');
  assert.equal(W.qhRoutineTitle(REFS[3]), 'ops.close_day(IN d date)\nProcedure', 'no return type, no Returns line');
});

// ---------- the tree, mounted ----------

const CONNS = [
  { id: 'srv-alpha', name: 'srv-alpha', engine: 'PostgreSQL 16', env: 'production', host: 'srv-alpha.example.internal', port: 5432,
    databases: [
      { id: 'shop', name: 'shop', tier: 'RO', tables: [], functionRefs: REFS },
      { id: 'billing', name: 'billing', tier: 'RO', tables: [], functionRefs: [REFS[0]] },
      { id: 'audit', name: 'audit', tier: 'RO', tables: [], functionRefs: [] },
    ] },
  { id: 'srv-click', name: 'srv-click', engine: 'ClickHouse 24.8', env: 'production', host: 'srv-click.example.internal', port: 9440,
    databases: [{ id: 'events', name: 'events', tier: 'RO', tables: [], functionRefs: REFS }] },
];

function mount() {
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
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx');
  const calls = { insert: [], script: [] };
  const noop = () => {};
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.Sidebar, {
    mode: 'conns', setMode: noop, conns: CONNS, connsLoading: false, schemaCache: {}, onLoadSchema: noop, onLoadRoles: noop, rolesCache: {},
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
  // Server rows start closed. Open both servers, then every database.
  for (const name of ['srv-alpha', 'srv-click']) {
    fire([...doc.querySelectorAll('.qh-tr')].find(e => !e.getAttribute('data-node') && e.textContent.includes(name)), 'click');
  }
  for (const id of ['srv-alpha/shop', 'srv-alpha/billing', 'srv-alpha/audit', 'srv-click/events']) fire(node(id), 'click');
  return { doc, fire, node, label, count, button, calls };
}

test('the folders appear after Views with their counts; an empty folder is not drawn', opts, () => {
  const ui = mount();
  assert.equal(ui.label('srv-alpha/shop/fn'), 'Functions');
  assert.equal(ui.count('srv-alpha/shop/fn'), '3', 'the aggregate and the window function count as functions');
  assert.equal(ui.label('srv-alpha/shop/pr'), 'Procedures');
  assert.equal(ui.count('srv-alpha/shop/pr'), '1');
  assert.equal(ui.count('srv-alpha/billing/fn'), '1');
  assert.equal(ui.node('srv-alpha/billing/pr'), null, 'no procedure, no Procedures folder');
  assert.equal(ui.node('srv-alpha/audit/fn'), null);
  assert.equal(ui.node('srv-alpha/audit/pr'), null);
  // Functions comes before Procedures, and nothing else under the database has an id.
  const rows = [...ui.doc.querySelectorAll('[data-node^="srv-alpha/shop/"]')].map(e => e.getAttribute('data-node'));
  assert.deepEqual(rows, ['srv-alpha/shop/fn', 'srv-alpha/shop/pr']);
});

test('a ClickHouse database shows no routine folder, even with refs in the payload', opts, () => {
  const ui = mount();
  assert.ok(ui.node('srv-click/events'), 'the database row is there');
  assert.equal(ui.node('srv-click/events/fn'), null);
  assert.equal(ui.node('srv-click/events/pr'), null);
});

test('a routine row shows schema.name(args) and hovers its kind and return type', opts, () => {
  const ui = mount();
  ui.fire(ui.node('srv-alpha/shop/fn'), 'click');
  ui.fire(ui.node('srv-alpha/shop/pr'), 'click');
  const fn = ui.node('srv-alpha/shop/fn/public.CalcTotal(p_id bigint)');
  assert.equal(ui.label('srv-alpha/shop/fn/public.CalcTotal(p_id bigint)'), 'public.CalcTotal(p_id bigint)');
  assert.equal(fn.getAttribute('data-tip'), 'public.CalcTotal(p_id bigint)\nFunction\nReturns numeric');
  assert.equal(ui.label('srv-alpha/shop/pr/ops.close_day(IN d date)'), 'ops.close_day(IN d date)');
  assert.equal(ui.node('srv-alpha/shop/pr/ops.close_day(IN d date)').getAttribute('data-tip'), 'ops.close_day(IN d date)\nProcedure');
  assert.equal(fn.getAttribute('draggable'), 'true', 'a routine drags into the editor like a table');
});

test('a double-click inserts the quoted, qualified name; the menu scripts it', opts, () => {
  const ui = mount();
  ui.fire(ui.node('srv-alpha/shop/fn'), 'click');
  ui.fire(ui.node('srv-alpha/shop/fn/public.CalcTotal(p_id bigint)'), 'dblclick');
  assert.deepEqual(ui.calls.insert, ['public."CalcTotal"'], 'a mixed-case PostgreSQL name is quoted');
  ui.fire(ui.node('srv-alpha/shop/fn/public.CalcTotal(p_id bigint)'), 'contextmenu');
  assert.equal(ui.doc.querySelector('.qh-ctx-title').textContent, 'public.CalcTotal(p_id bigint)');
  assert.equal(ui.button(/^Select top 100 rows$/), undefined, 'no table items on a routine');
  ui.fire(ui.button(/^Script as CREATE$/), 'click');
  assert.deepEqual(ui.calls.script, [['srv-alpha', 'shop', 'public."CalcTotal"']]);
  ui.fire(ui.node('srv-alpha/shop/fn/public.CalcTotal(p_id bigint)'), 'contextmenu');
  ui.fire(ui.button(/^Insert name at caret$/), 'click');
  assert.deepEqual(ui.calls.insert, ['public."CalcTotal"', 'public."CalcTotal"']);
});

test('the app wires the insert to the editor and the mock sends routines', () => {
  const { readFileSync } = require_('node:fs');
  const { resolve, dirname } = require_('node:path');
  const here = dirname(new URL(import.meta.url).pathname);
  const read = (f) => readFileSync(resolve(here, '..', '..', f), 'utf8');
  assert.match(read('qh-app.jsx'), /onInsertText=\{insertTreeName\}/);
  assert.match(read('qh-panels.jsx'), /<SchemaTree [^>]*onInsertText=\{onInsertText\}/);
  assert.match(read('qh-api-mock.jsx'), /functions: fns\.map\(f => f\.n\), functionRefs:/);
});
