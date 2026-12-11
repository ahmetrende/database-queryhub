// The list after `schema.` (Devart A2, gap plan PR-4, 2026-12-11).
//
//   * After a schema the catalog knows, the list holds only the tables of that
//     schema, then its functions. A column cannot follow a schema directly.
//   * The list opens right after the dot, with nothing typed. A system
//     qualifier (`sys.`) opens it too. CREATE does not: the name is new there.
//   * The name goes in bare, because the schema is typed already.
//   * `EXEC dbo.|` lists only the routines of `dbo`.
// Every engine: the pools are the same shape for each one.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

// Two schemas with a table of the same name, as editorSchema builds them.
const SCHEMA = {
  tables: ['orders', 'order_items', 'orders', 'users', 'audit'],
  columns: ['order_id', 'amount', 'email'],
  dbs: ['app'],
  tableCols: {},
  tableColsQ: { 'sales.orders': [], 'sales.order_items': [], 'archive.orders': [], 'auth.users': [], 'archive.audit': [] },
  qualify: { orders: null, order_items: 'sales.order_items', users: 'auth.users', audit: 'archive.audit' },
  schemas: ['archive', 'auth', 'Sales'],
  systemTables: ['sys.objects', 'sys.dm_exec_sessions'],
  functions: ['order_total', 'load_day', 'hash_pw'],
  functionKind: { order_total: 'function', load_day: 'procedure', hash_pw: 'function' },
  functionSigs: {
    order_total: [{ s: 'Sales', n: 'order_total', k: 'function', args: 'id int', ret: 'numeric' }],
    load_day: [{ s: 'Sales', n: 'load_day', k: 'procedure', args: 'd date', ret: '' }],
    hash_pw: [{ s: 'auth', n: 'hash_pw', k: 'function', args: 'p text', ret: 'text' }],
  },
};
// The case of the SCHEMA keys does not matter: `Sales` is the catalog's name.
SCHEMA.tableColsQ['Sales.orders'] = SCHEMA.tableColsQ['sales.orders'];
delete SCHEMA.tableColsQ['sales.orders'];
SCHEMA.tableColsQ['Sales.order_items'] = [];
delete SCHEMA.tableColsQ['sales.order_items'];

const ENGINES = ['postgres', 'mssql', 'clickhouse', 'athena'];
const at = (sql, engine = 'postgres', opts) => {
  const c = sql.indexOf('|');
  return W.qhBuildSuggest(sql.replace('|', ''), c, SCHEMA, engine, opts);
};
const labels = (r) => (r ? r.items.map(i => i.label) : []);

test('after a known schema only its tables are listed', () => {
  for (const eng of ENGINES) {
    assert.deepEqual(labels(at('select * from archive.|', eng)), ['audit', 'orders'], eng);
    assert.deepEqual(labels(at('select * from auth.u|', eng)), ['users'], eng);
  }
});

test('the schema matches in any case', () => {
  assert.deepEqual(labels(at('select * from sales.|')), ['order_items', 'orders', 'order_total']);
  assert.deepEqual(labels(at('SELECT * FROM SALES.ord|')), ['order_items', 'orders', 'order_total']);
});

test('the name goes in bare and replaces the typed word only', () => {
  const r = at('select * from sales.order_i|');
  const it = r.items.find(i => i.label === 'order_items');
  assert.equal(it.text, 'order_items', 'the schema is typed already');
  assert.equal(it.start, undefined, 'the range starts at the word, not at the schema');
  assert.equal(r.start, 'select * from sales.'.length);
});

test('a procedure is no FROM entry', () => {
  assert.ok(!labels(at('select * from sales.|')).includes('load_day'));
});

test('in a column position a schema gives tables and functions, no columns', () => {
  const l = labels(at('select auth.|'));
  assert.deepEqual(l, ['users', 'hash_pw']);
  assert.ok(!l.includes('email'));
  const fn = at('select auth.h|').items.find(i => i.label === 'hash_pw');
  assert.equal(fn.text, 'hash_pw(');
});

test('the list opens right after the dot only for a known qualifier', () => {
  assert.ok(at('select * from archive.|'), 'a catalog schema');
  assert.ok(labels(at('select * from sys.|', 'mssql')).includes('sys.objects'), 'a system qualifier');
  assert.equal(at('select * from nowhere.|'), null, 'an unknown qualifier: nothing typed, nothing opens');
  assert.equal(at('select o.|'), null, 'an alias is the column list of the editor, not this list');
  assert.equal(at('create table archive.|'), null, 'a new name follows the dot in CREATE');
  assert.equal(at("select 'archive.|"), null, 'a string');
});

test('an unknown qualifier keeps the old list once a letter is typed', () => {
  // An alias, a table or a schema the catalog does not name: nothing is hidden.
  const l = labels(at('select * from nowhere.ord|'));
  assert.ok(l.includes('orders') && l.includes('order_items'));
});

test('EXEC after a known schema lists only its procedures', () => {
  assert.deepEqual(labels(at('EXEC sales.|', 'mssql')), ['load_day']);
  assert.deepEqual(labels(at('EXEC |', 'mssql', { force: true })), ['load_day']);
  assert.ok(!labels(at('EXEC auth.h|', 'mssql')).includes('order_total'));
});

test('DROP, UPDATE and INSERT INTO take the same list', () => {
  assert.deepEqual(labels(at('drop table archive.|')), ['audit', 'orders']);
  assert.deepEqual(labels(at('update auth.|')), ['users']);
  assert.deepEqual(labels(at('insert into archive.a|')), ['audit']);
  assert.deepEqual(labels(at('delete from auth.|')), ['users'], 'no function is a DELETE target');
  assert.deepEqual(labels(at('select * from a join auth.|')), ['users', 'hash_pw'], 'a JOIN takes a table-valued function');
});

// ---------------------------------------------------------------------------
// The real editor: typing the dot opens the list
// ---------------------------------------------------------------------------

function mount(initial, engineId = 'postgres') {
  const d = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: d.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = d.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = {};
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.v = v;
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId, onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    win, drv, ctl,
    typeAt(pos, ch) {
      drv.caret(pos);
      React.act(() => {
        drv.beforeInput('insertText', ch);
        drv.input(drv.text.slice(0, pos) + ch + drv.text.slice(pos), pos + 1, 'insertText', ch);
      });
    },
    press(key, mods = {}) { React.act(() => { drv.key(key, mods); }); },
    popup() { return win.document.querySelector('.qh-ac-ed'); },
    opts() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')).map(o => o.textContent); },
  };
}

test('typing the dot after a schema opens its tables', dom, () => {
  const sql = 'select * from archive';
  const ed = mount(sql);
  ed.typeAt(sql.length, '.');
  assert.ok(ed.popup(), 'the list opens at the dot');
  const o = ed.opts();
  assert.ok(o[0].startsWith('audit') && o[1].startsWith('orders'), JSON.stringify(o));
  assert.equal(o.length, 2);
  ed.press('Enter');
  // The FROM entry gets its alias (the auto-alias rule), as after any table.
  assert.match(ed.ctl.v, /^select \* from archive\.audit( a)?$/);
});

test('typing the dot after an alias or an unknown word opens nothing new', dom, () => {
  const sql = 'select * from nowhere';
  const ed = mount(sql);
  ed.typeAt(sql.length, '.');
  assert.equal(ed.popup(), null);
});
