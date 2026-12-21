// Two gaps design reported on 2026-07-30, and the shapes they must not regress to.
//
// (H) No function was EVER suggested. The catalog did not scan routines at all,
//     so `count`, a stored procedure, and the operator's own helpers were all
//     invisible — and the pool was Postgres-shaped for every engine.
// (I) `sys.dm_` suggested nothing while the bare `dm_` worked. The system pool
//     stores QUALIFIED names, so after a dot the token is only the tail and the
//     stored string could never prefix-match it.
//
// Both are exercised through the real qhBuildSuggest, with the pools shaped the
// way routes_data now sends them.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const win = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
const suggest = win.qhBuildSuggest;

// Shaped like the editorSchema qh-app builds: bare-name pools plus the maps that
// decide what gets INSERTED.
const SCHEMA = {
  tables: ['orders', 'order_items', 'dm_report'],
  columns: ['order_id', 'amount'],
  dbs: ['app'],
  tableCols: {},
  qualify: { orders: 'sales.orders', order_items: 'sales.order_items' },
  systemTables: ['sys.dm_exec_sessions', 'sys.dm_exec_requests', 'sys.objects',
                 'pg_catalog.pg_class'],
  functions: ['count_orders', 'order_total', 'dm_summary'],
  functionKind: { count_orders: 'function', order_total: 'function',
                  dm_summary: 'procedure' },
};

const at = (sql, engine = 'postgres') => suggest(sql, sql.length, SCHEMA, engine);
const labels = (r) => (r ? r.items.map(i => i.label) : []);
const pick = (r, label) => (r ? r.items.find(i => i.label === label) : undefined);

// ---------------------------------------------------------------------------
// (H) functions exist at all
// ---------------------------------------------------------------------------

test('a function is offered in a select list', () => {
  const r = at('select count_ord');
  assert.ok(labels(r).includes('count_orders'),
    'no routine was suggested — the pool the catalog now fills is not being read');
});

test('a function inserts itself called, with the caret inside the parens', () => {
  const it = pick(at('select order_tot'), 'order_total');
  assert.equal(it.text, 'order_total(',
    'accepting a function should leave you typing the argument, not the parens');
  assert.equal(it.type, 'function');
});

test('a table-valued function is offered after FROM', () => {
  // A routine can be the FROM entry, so table mode must not exclude the pool.
  assert.ok(labels(at('select * from dm_su')).includes('dm_summary'));
});

test('a column still outranks a same-prefixed function in a select list', () => {
  // Ordering matters more than membership here: adding a pool must not push the
  // thing people actually type out of a 12-item list.
  const l = labels(at('select order_'));
  assert.ok(l.indexOf('order_id') < l.indexOf('order_total'),
    `column should come first, got ${JSON.stringify(l.slice(0, 4))}`);
});

// ---------------------------------------------------------------------------
// (I) qualified system objects after a dot
// ---------------------------------------------------------------------------

test('sys.dm_ offers the dm_* system views', () => {
  const l = labels(at('select * from sys.dm_'));
  assert.ok(l.includes('sys.dm_exec_sessions'),
    'the reported bug: a dotted system qualifier matched nothing');
  assert.ok(l.includes('sys.dm_exec_requests'));
});

test('accepting one replaces the token only, never the qualifier', () => {
  // The doubled-schema bug, one dot to the left: the qualifier is already typed.
  const it = pick(at('select * from sys.dm_exec_s'), 'sys.dm_exec_sessions');
  assert.equal(it.text, 'dm_exec_sessions',
    'the insert re-qualified a name the user had already qualified');
});

test('a foreign qualifier is not offered inside sys.', () => {
  const l = labels(at('select * from sys.pg_cl'));
  assert.ok(!l.includes('pg_catalog.pg_class'),
    'pg_catalog.* is noise inside sys. — the qualifier must be respected');
});

test('the bare form keeps working', () => {
  // It always did; this is the half that must not break while fixing the other.
  assert.ok(labels(at('select * from dm_')).includes('dm_report'));
});

test('an unqualified system name is still reachable without a dot', () => {
  assert.ok(labels(at('select * from sys.ob')).includes('sys.objects'));
});

// ---------------------------------------------------------------------------
// engine dimension
// ---------------------------------------------------------------------------

test('quoting follows the engine, for functions too', () => {
  // MSSQL brackets what Postgres double-quotes. A pool that ignores the engine
  // produces SQL the target rejects.
  const S = { ...SCHEMA, functions: ['Order Total'], functionKind: {} };
  const pg = suggest('select Order T', 14, S, 'postgres');
  const ms = suggest('select Order T', 14, S, 'mssql');
  const g = (r) => (r.items.find(i => i.label === 'Order Total') || {}).text;
  assert.equal(g(pg), '"Order Total"(');
  assert.equal(g(ms), '[Order Total](');
});

test('an engine with no routines in the catalog simply offers none', () => {
  // A spec-only engine has no routine scan, so the pool arrives empty. That is a
  // real answer and must not throw.
  const S = { ...SCHEMA, functions: [], functionKind: {} };
  const r = suggest('select count_ord', 17, S, 'clickhouse');
  // No row matches the whole word. Only the rows of its longest start show,
  // and Enter keeps the typed word (qhListKey).
  assert.ok(r === null || (r.partial && r.weak), 'an empty pool gives no full match');
});

test('a missing functions pool does not throw', () => {
  // Older payloads, and the design prototype's mock, have no `functions` key.
  const { functions, functionKind, ...S } = SCHEMA;
  assert.doesNotThrow(() => suggest('select ord', 10, S, 'postgres'));
});

// ---------------------------------------------------------------------------
// Built-in functions in the list (Devart A9, 2026-12-10)
// ---------------------------------------------------------------------------

const fnItems = (r, label) => (r ? r.items.filter(i => i.type === 'function' && i.label === label) : []);

test('a built-in function is offered on PostgreSQL, called, as PostgreSQL writes it', () => {
  const it = pick(at('select su'), 'sum');
  assert.ok(it, 'sum is not in the list');
  assert.equal(it.type, 'function');
  assert.equal(it.text, 'sum(');
  assert.equal(it.desc, 'numeric');
});

test('a built-in function on SQL Server keeps the engine case', () => {
  const it = pick(at('select su', 'mssql'), 'SUM');
  assert.ok(it, 'SUM is not in the list');
  assert.equal(it.text, 'SUM(');
});

test('a ClickHouse built-in keeps its mixed case', () => {
  assert.equal(pick(at('select countI', 'clickhouse'), 'countIf').text, 'countIf(');
  assert.equal(pick(at('select todat', 'clickhouse'), 'toDate').text, 'toDate(');
});

test('an overloaded built-in shows once', () => {
  assert.equal(fnItems(at('select substr'), 'substring').length, 1);
});

test('a built-in that the catalog also has shows once, as the catalog routine', () => {
  const schema = { ...SCHEMA, functions: [...SCHEMA.functions, 'SUM'] };
  const r = suggest('select su', 9, schema, 'postgres');
  const sums = r.items.filter(i => i.type === 'function' && i.label.toLowerCase() === 'sum');
  assert.equal(sums.length, 1);
  assert.equal(sums[0].label, 'SUM');
});

test('a catalog routine goes before a built-in with the same start', () => {
  const ls = labels(at('select count'));
  assert.ok(ls.indexOf('count_orders') >= 0 && ls.indexOf('count') >= 0);
  // `count` is an exact match, so it goes first. A prefix match of the
  // catalog goes before a prefix match of a built-in.
  const r2 = labels(at('select coun'));
  assert.ok(r2.indexOf('count_orders') < r2.indexOf('count'), r2.join(','));
});

test('NOW is the function now(, not a bare keyword', () => {
  const r = at('select no');
  assert.equal(pick(r, 'now').text, 'now(');
  assert.equal(r.items.filter(i => i.type === 'keyword' && i.label === 'NOW').length, 0);
});

test('no built-in function in a table slot or after a table', () => {
  assert.ok(!labels(at('select * from su')).includes('sum'));
  assert.ok(!labels(at('select * from orders o wh')).some(l => l === 'width_bucket'));
});

test('one or two letters match a built-in at its start only', () => {
  assert.ok(!labels(at('select x')).includes('max'));
  assert.ok(labels(at('select ax')).every(l => l !== 'max'));
  assert.ok(labels(at('select tri')).includes('trim'));
  assert.ok(labels(at('select ubs')).includes('substring'), 'three letters match inside the name');
});

// ---------------------------------------------------------------------------
// Keywords by place (Devart A5, 2026-12-10)
// ---------------------------------------------------------------------------

const kws = (sql, engine = 'postgres') => (at(sql, engine) || { items: [] }).items
  .filter(i => i.type === 'keyword' && !i.label.includes(' ')).map(i => i.label);

test('the start of a statement offers statement keywords, before names', () => {
  const sch = { ...SCHEMA, tables: [...SCHEMA.tables, 'selection_log'] };
  const r = suggest('sel', 3, sch, 'postgres');
  assert.equal(r.items[0].label, 'SELECT');
  assert.ok(!kws('d').includes('DESC'), 'DESC cannot start a statement');
  assert.ok(kws('d').includes('DELETE'));
});

test('a value place has no word that needs a value on its left', () => {
  assert.ok(!kws('select * from orders where a').includes('AND'));
  assert.ok(!kws('select * from orders where a').includes('ASC'));
  assert.ok(!kws('select fr').includes('FROM'));
  assert.ok(kws('select * from orders where a = 1 or ex').includes('EXISTS'));
  assert.ok(kws('select * from orders where a is n').includes('NULL'));
  assert.ok(kws('select * from orders where a is n').includes('NOT'));
});

test('after a value the words that join or end it show, not CASE or EXISTS', () => {
  assert.ok(kws('select * from orders where amount > 1 a').includes('AND'));
  assert.ok(kws('select amount f').includes('FROM'));
  assert.ok(!kws('select amount c').includes('CASE'));
  assert.ok(!kws('select amount e').includes('EXISTS'));
  assert.ok(kws('select * from orders order by amount d').includes('DESC'));
  assert.ok(kws('select * from orders where amount n').includes('NOT'));
});

test('a select-list star is a value, a product sign is not', () => {
  assert.ok(kws('select * f').includes('FROM'));
  assert.ok(!kws('select amount * f').includes('FROM'));
});

test('a subquery and a set operation still offer SELECT', () => {
  assert.ok(kws('select * from orders where order_id in (s').includes('SELECT'));
  assert.ok(kws('select 1 union all s').includes('SELECT'));
  assert.ok(kws('insert into orders s').includes('SELECT'));
  assert.ok(kws('with a as (select 1) s').includes('SELECT'));
  assert.ok(!kws('select * from orders where amount = s').includes('SELECT'));
});

test('window, filter and CASE words stay where they belong', () => {
  // PARTITION alone is no SQL: its row is PARTITION BY (Devart F7).
  const over = (at('select count(*) over (p') || { items: [] }).items.map(i => i.label);
  assert.ok(over.includes('PARTITION BY') && !over.includes('PARTITION'));
  assert.ok(kws('select count(*) filter (w').includes('WHERE'));
  assert.ok(kws('select case w').includes('WHEN'));
  assert.ok(kws("select case when a then 'x' e").includes('ELSE'));
  assert.ok(kws("select case when a then 'x' e").includes('END'));
});

test('SQL Server TOP shows after SELECT', () => {
  assert.ok(kws('select t', 'mssql').includes('TOP'));
});

test('a statement that is not plain DML keeps every keyword', () => {
  assert.ok(kws('create table t (a int n').includes('NULL'));
  assert.ok(kws('alter table orders a').includes('ADD'));
});
