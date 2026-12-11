// Tables that the script creates (2026-12-11, Devart A21).
//
//   * The typing list offers a table that the same script creates before the
//     caret: CREATE TABLE (also TEMP, UNLOGGED, IF NOT EXISTS), CREATE TABLE
//     AS SELECT and SELECT INTO. On SQL Server also #t, ##t and a table
//     variable (DECLARE @t TABLE).
//   * A column list gives the columns after `alias.` and in the bare column
//     position. AS SELECT and SELECT INTO give the table only.
//   * A CREATE after the caret, in a string or in a comment does not count.
//   * A name that the catalog also has shows once, as the catalog's table.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver } from './_editor.mjs';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const SCHEMA = {
  tables: ['orders', 'users'],
  columns: ['id', 'user_id', 'total', 'email'],
  dbs: [],
  tableCols: { orders: ['id', 'user_id', 'total'], users: ['id', 'email'] },
  tableColsQ: { 'public.orders': ['id', 'user_id', 'total'], 'public.users': ['id', 'email'] },
  tableMeta: {},
  tableMetaQ: {},
  qualify: { orders: 'public.orders', users: 'public.users' },
  systemTables: [],
  functions: [],
  functionKind: {},
  schemas: ['public', 'dbo'],
  tableInfo: {},
  tableInfoQ: {},
};

const split = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
const sug = (sql, eng = 'postgres', opts) => { const [t, c] = split(sql); return W.qhBuildSuggest(t, c, SCHEMA, eng, opts); };
const script = (sql, eng = 'postgres', opts) => { const [t, c] = split(sql); return W.qhScriptTables(t, c, eng, opts); };
const alias = (sql, eng = 'postgres', live = null) => { const [t, c] = split(sql); return W.qhAliasColumns(t, c, SCHEMA, eng, live); };
const colList = (sql, eng = 'postgres') => { const [t, c] = split(sql); return W.qhColumnList(t, c, SCHEMA, eng, null); };
const texts = (r) => (r ? r.items : []).map(i => i.text);
const picks = (r) => r.items.filter(i => !i.header).map(i => i.label);
const row = (r, text) => (r ? r.items : []).find(i => i.text === text);

const PG_TMP = 'CREATE TEMP TABLE tmp_x (id int, name text);\n';

// ---------- PostgreSQL ----------

test('a temp table of the script is offered after FROM, as a table', () => {
  const r = sug(PG_TMP + 'SELECT * FROM tm|');
  const it = row(r, 'tmp_x');
  assert.ok(it, 'tmp_x is offered');
  assert.equal(it.type, 'table');
  assert.equal(it.label, 'tmp_x');
  assert.equal(it.desc, 'in script');
  // JOIN, UPDATE, INSERT INTO and DELETE FROM are table slots too.
  for (const tail of ['SELECT * FROM orders o JOIN tm|', 'UPDATE tm|', 'INSERT INTO tm|', 'DELETE FROM tm|']) {
    assert.ok(row(sug(PG_TMP + tail), 'tmp_x'), tail);
  }
  // Ctrl+Space with nothing typed lists it too.
  assert.ok(row(sug(PG_TMP + 'SELECT * FROM |', 'postgres', { force: true }), 'tmp_x'));
});

test('TEMPORARY, UNLOGGED and IF NOT EXISTS are read', () => {
  const names = script('CREATE TEMPORARY TABLE a1 (x int);\nCREATE UNLOGGED TABLE a2 (x int);\n'
    + 'CREATE TABLE IF NOT EXISTS a3 (x int);\nSELECT 1|').map(e => e.name);
  assert.deepEqual(names, ['a1', 'a2', 'a3']);
});

test('the columns of a temp table follow its alias and fill the bare column position', () => {
  const r = alias(PG_TMP + 'SELECT t.| FROM tmp_x t');
  assert.equal(r.kind, 'ready');
  assert.deepEqual(picks(r), ['id', 'name']);
  assert.equal(r.items.find(i => i.label === 'id').colType, 'int');
  assert.deepEqual(picks(alias(PG_TMP + 'SELECT tmp_x.na| FROM tmp_x')), ['name']);
  assert.deepEqual(picks(colList(PG_TMP + 'SELECT | FROM tmp_x')), ['id', 'name']);
});

test('the column list stops at the constraints', () => {
  const [e] = script('CREATE TABLE t1 (id bigint NOT NULL PRIMARY KEY, amount numeric(10, 2) DEFAULT 0,'
    + ' CONSTRAINT t1_ck CHECK (amount >= 0));\n|');
  assert.deepEqual(e.cols, [{ name: 'id', type: 'bigint' }, { name: 'amount', type: 'numeric(10, 2)' }]);
});

test('SELECT INTO and CREATE TABLE AS give the table without columns', () => {
  const sql = 'SELECT id, total INTO TEMP tmp_ids FROM orders;\nSELECT * FROM tmp_i|';
  const it = row(sug(sql), 'tmp_ids');
  assert.ok(it, 'tmp_ids is offered');
  assert.equal(it.type, 'table');
  const [e] = script(sql);
  assert.equal(e.name, 'tmp_ids');
  assert.equal(e.cols, null);
  assert.equal(alias('SELECT id INTO TEMP tmp_ids FROM orders;\nSELECT i.| FROM tmp_ids i'), null, 'no columns are made up');
  const [a] = script('CREATE TEMP TABLE tmp_a AS SELECT * FROM orders;\n|');
  assert.equal(a.name, 'tmp_a');
  assert.equal(a.cols, null);
});

test('INSERT INTO and a SELECT INTO in a routine body create no table', () => {
  assert.deepEqual(script('INSERT INTO orders SELECT * FROM orders;\n|'), []);
  assert.deepEqual(script('SELECT count(*) INTO n FROM orders;\n|', 'postgres', { noSelectInto: true }), []);
});

// ---------- SQL Server ----------

const MS_TMP = 'CREATE TABLE #tmp (id int, amount money);\n';

test('SQL Server: a #temp table is offered after FROM #, with the # signs in the range', () => {
  const sql = MS_TMP + 'SELECT * FROM #|';
  const [t] = split(sql);
  const r = sug(sql, 'mssql');
  assert.deepEqual(texts(r), ['#tmp']);
  assert.equal(r.items[0].type, 'table');
  assert.equal(r.items[0].desc, 'temp table');
  assert.equal(r.start, t.lastIndexOf('#'));
  assert.equal(r.end, t.length);
  // A typed word without the # finds it too.
  assert.ok(row(sug(MS_TMP + 'SELECT * FROM tm|', 'mssql'), '#tmp'));
  // ##global and a schema-qualified table.
  assert.deepEqual(texts(sug('CREATE TABLE ##g (a int);\nSELECT * FROM ##|', 'mssql')), ['##g']);
  assert.ok(row(sug('CREATE TABLE dbo.load_x (a int);\nSELECT * FROM load|', 'mssql'), 'dbo.load_x'));
  assert.ok(row(sug('CREATE TABLE dbo.load_x (a int);\nSELECT * FROM dbo.lo|', 'mssql'), 'load_x'), 'after dbo. the name goes in bare');
});

test('SQL Server: CREATE TABLE # is a new name and SELECT INTO # too', () => {
  assert.equal(sug(MS_TMP + 'CREATE TABLE #|', 'mssql'), null);
  assert.equal(sug(MS_TMP + 'SELECT * INTO #|', 'mssql'), null);
  assert.deepEqual(texts(sug(MS_TMP + 'INSERT INTO #|', 'mssql')), ['#tmp']);
});

test('SQL Server: the columns of a #temp table follow its alias', () => {
  assert.deepEqual(picks(alias(MS_TMP + 'SELECT t.| FROM #tmp t', 'mssql')), ['id', 'amount']);
  assert.deepEqual(picks(colList(MS_TMP + 'SELECT | FROM #tmp', 'mssql')), ['id', 'amount']);
});

test('SQL Server: SELECT INTO #t gives the table without columns', () => {
  const sql = 'SELECT id INTO #ids FROM orders;\nSELECT * FROM #|';
  assert.deepEqual(texts(sug(sql, 'mssql')), ['#ids']);
  assert.equal(alias('SELECT id INTO #ids FROM orders;\nSELECT i.| FROM #ids i', 'mssql', () => undefined), null,
    'no lookup for a temp table');
});

const MS_TV = 'DECLARE @n int, @t TABLE (id int, code varchar(10));\n';

test('SQL Server: a table variable is a table in a table slot', () => {
  const r = sug(MS_TV + 'SELECT * FROM @|', 'mssql');
  assert.equal(r.items[0].text, '@t');
  assert.equal(r.items[0].type, 'table', 'the table variable goes first, as a table');
  assert.equal(r.items.find(i => i.text === '@n').type, 'variable');
  // Outside a table slot the old variable list stays.
  assert.equal(sug(MS_TV + 'SELECT @|', 'mssql').items.find(i => i.text === '@t').type, 'variable');
  // A typed word without the @ finds it too.
  const it = row(sug(MS_TV + 'SELECT * FROM t|', 'mssql'), '@t');
  assert.ok(it);
  assert.equal(it.desc, 'table variable');
  assert.deepEqual(picks(alias(MS_TV + 'SELECT x.| FROM @t x', 'mssql')), ['id', 'code']);
});

test('SQL Server: a GO line ends a table variable, not a #temp table', () => {
  const list = script(MS_TMP + MS_TV + 'GO\nSELECT 1|', 'mssql');
  assert.deepEqual(list.map(e => e.name), ['#tmp']);
});

// ---------- what does not count ----------

test('a CREATE after the caret is not offered', () => {
  assert.equal(row(sug('SELECT * FROM tmp|;\n' + PG_TMP), 'tmp_x'), undefined);
  assert.deepEqual(script('SELECT 1|;\n' + PG_TMP), []);
  assert.equal(row(sug('SELECT * FROM #|;\n' + MS_TMP, 'mssql'), '#tmp'), undefined);
});

test('a CREATE in a comment or a string is not offered', () => {
  assert.equal(row(sug('/* CREATE TEMP TABLE tmp_c (a int); */\nSELECT * FROM tmp|'), 'tmp_c'), undefined);
  assert.equal(row(sug('-- CREATE TEMP TABLE tmp_c (a int);\nSELECT * FROM tmp|'), 'tmp_c'), undefined);
  assert.equal(row(sug("SELECT 'CREATE TABLE tmp_s (a int)';\nSELECT * FROM tmp|"), 'tmp_s'), undefined);
  assert.equal(row(sug("EXEC('CREATE TABLE #s (a int)');\nSELECT * FROM #s|", 'mssql'), '#s'), undefined);
});

test('a DROP TABLE before the caret takes the table off the list', () => {
  assert.equal(row(sug(PG_TMP + 'DROP TABLE tmp_x;\nSELECT * FROM tm|'), 'tmp_x'), undefined);
  assert.deepEqual(texts(sug(MS_TMP + 'DROP TABLE IF EXISTS #tmp;\nCREATE TABLE #tmp2 (a int);\nSELECT * FROM #|', 'mssql')), ['#tmp2']);
});

test('a script table that the catalog also has shows once, as the catalog row', () => {
  const r = sug('CREATE TEMP TABLE orders (id int);\nSELECT * FROM ord|');
  const rows = r.items.filter(i => i.label === 'orders');
  assert.equal(rows.length, 1);
  assert.equal(rows[0].text, 'public.orders');
  assert.equal(rows[0].desc, undefined, 'the catalog row');
  // The catalog also gives the columns.
  assert.deepEqual(picks(alias('CREATE TEMP TABLE orders (other int);\nSELECT o.| FROM orders o')), ['id', 'user_id', 'total']);
});

test('the other positions keep the old list', () => {
  // A new table name gets no script table.
  assert.equal(row(sug(PG_TMP + 'CREATE TABLE tm|'), 'tmp_x'), undefined);
  // The select list gets no script table.
  assert.equal(row(sug(PG_TMP + 'SELECT tm|'), 'tmp_x'), undefined);
  // Other engines read no script tables.
  assert.deepEqual(script(PG_TMP + 'SELECT 1|', 'clickhouse'), []);
});

// ---------- the popup, in the real editor ----------

function mount(initial, engineId) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  function Host() {
    const [v, setV] = React.useState(initial);
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId, onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    typeAt(pos, ch) {
      drv.caret(pos);
      React.act(() => {
        drv.beforeInput('insertText', ch);
        drv.input(drv.text.slice(0, pos) + ch + drv.text.slice(pos), pos + 1, 'insertText', ch);
      });
    },
    popup() { return win.document.querySelector('.qh-ac-ed'); },
    names() {
      return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt'))
        .map(o => o.querySelector('.qh-ac-ed-name').firstChild.textContent);
    },
  };
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

test('typing after FROM lists the temp table of the script', dom, () => {
  const text = PG_TMP + 'SELECT * FROM tm';
  const ed = mount(text, 'postgres');
  ed.typeAt(text.length, 'p');
  assert.ok(ed.popup(), 'the list is open');
  assert.ok(ed.names().includes('tmp_x'), 'tmp_x is in the list');
});

test('typing the dot lists the columns of the temp table', dom, () => {
  const text = PG_TMP + 'SELECT t FROM tmp_x t';
  const ed = mount(text, 'postgres');
  ed.typeAt(text.indexOf('SELECT t') + 8, '.');
  assert.ok(ed.popup() && ed.popup().classList.contains('is-cols'), 'the column list');
  assert.deepEqual(ed.names(), ['id', 'name']);
});

test('typing # on SQL Server lists the #temp tables', dom, () => {
  const text = MS_TMP + 'SELECT * FROM ';
  const ed = mount(text, 'mssql');
  ed.typeAt(text.length, '#');
  assert.deepEqual(ed.names(), ['#tmp']);
});
