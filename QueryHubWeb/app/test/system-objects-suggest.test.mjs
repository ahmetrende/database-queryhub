// System views and functions in the typing list (Devart A8, gap plan PR-13,
// 2026-12-11).
//
//   * Each engine has a practical set of system views (QH_ENGINES.system).
//     qhSystemObjectNames gives them with their qualifier.
//   * PostgreSQL: `pg_sta` finds pg_stat_activity and inserts it bare.
//     `pg_catalog.` and `information_schema.` list their own views.
//   * SQL Server: `sys.` and `INFORMATION_SCHEMA.` list their views.
//     sys.dm_exec_sql_text and sys.dm_db_index_physical_stats are functions.
//   * ClickHouse: `system.` lists the system tables, and the tree has a
//     System tables node. The server allows these schemas (engines.py).
//   * Athena: no system objects, because the server refuses information_schema.
//   * After a system qualifier the list holds only the objects of that
//     qualifier, not the tables of the catalog.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const BASE = {
  tables: ['orders', 'order_items'],
  columns: ['order_id', 'amount'],
  dbs: ['app'],
  tableCols: {},
  tableColsQ: { 'public.orders': [], 'public.order_items': [] },
  qualify: { orders: 'public.orders', order_items: 'public.order_items' },
  schemas: ['public'],
  functions: [],
  functionKind: {},
  functionSigs: {},
};
// The schema that editorSchema (qh-app.jsx) builds for an engine.
const schemaFor = (eng) => ({
  ...BASE,
  systemTables: W.qhSystemObjectNames(eng),
  systemFunctions: (W.QH_ENGINES[eng] && W.QH_ENGINES[eng].systemFunctions) || [],
});
const at = (sql, eng = 'postgres') => {
  const c = sql.indexOf('|');
  return W.qhBuildSuggest(sql.replace('|', ''), c, schemaFor(eng), eng);
};
const labels = (r) => (r ? r.items.map(i => i.label) : []);
const pick = (r, label) => (r ? r.items.find(i => i.label === label) : undefined);
const flat = (eng) => [].concat(...Object.values(W.QH_ENGINES[eng].system));

// ---------------------------------------------------------------------------
// The lists
// ---------------------------------------------------------------------------

test('each engine has a practical set of system objects, with no duplicates', () => {
  for (const eng of ['postgres', 'mssql', 'clickhouse']) {
    const names = flat(eng);
    assert.ok(names.length >= 20 && names.length <= 45, eng + ': ' + names.length);
    assert.equal(new Set(names).size, names.length, eng + ' has a duplicate');
  }
});

test('the typing-list pool carries the qualifier of each name', () => {
  const pg = W.qhSystemObjectNames('postgres');
  assert.ok(pg.includes('pg_catalog.pg_stat_activity'));
  assert.ok(pg.includes('pg_catalog.pg_locks'));
  assert.ok(pg.includes('information_schema.tables'));
  // An extension view lives in the schema of its extension, not pg_catalog.
  assert.ok(pg.includes('pg_stat_statements'));
  assert.ok(!pg.includes('pg_catalog.pg_stat_statements'));
  for (const eng of ['mssql', 'clickhouse']) {
    for (const n of W.qhSystemObjectNames(eng)) assert.ok(n.includes('.'), eng + ': ' + n);
  }
});

// ---------------------------------------------------------------------------
// PostgreSQL
// ---------------------------------------------------------------------------

test('PostgreSQL: pg_sta offers pg_stat_activity, inserted bare', () => {
  const r = at('select * from pg_sta|');
  assert.ok(labels(r).includes('pg_stat_activity'), JSON.stringify(labels(r)));
  const it = pick(r, 'pg_stat_activity');
  assert.equal(it.text, 'pg_stat_activity');
  assert.equal(it.type, 'system');
});

test('PostgreSQL: a system view is offered in a select list too', () => {
  assert.ok(labels(at('select pg_stat_a|')).includes('pg_stat_activity'));
});

test('PostgreSQL: the extension view is offered bare', () => {
  const it = pick(at('select * from pg_stat_st|'), 'pg_stat_statements');
  assert.ok(it);
  assert.equal(it.text, 'pg_stat_statements');
});

test('PostgreSQL: information_schema. lists its views and nothing else', () => {
  const l = labels(at('select * from information_schema.|'));
  assert.ok(l.includes('information_schema.tables'));
  assert.ok(l.includes('information_schema.columns'));
  assert.ok(l.includes('information_schema.key_column_usage'));
  assert.equal(l.length, flat('postgres').filter(n => n.startsWith('information_schema.')).length);
  assert.ok(l.every(n => n.startsWith('information_schema.')), JSON.stringify(l));
  assert.ok(!l.includes('orders'), 'a catalog table is in no system schema');
});

test('PostgreSQL: the name after information_schema. goes in bare', () => {
  const r = at('select * from information_schema.tab|');
  const it = pick(r, 'information_schema.tables');
  assert.equal(it.text, 'tables');
  assert.equal(r.start, 'select * from information_schema.'.length);
});

test('PostgreSQL: pg_catalog. lists the pg_* views, not the extension view', () => {
  const l = labels(at('select * from pg_catalog.|'));
  assert.ok(l.includes('pg_catalog.pg_stat_activity'));
  assert.ok(l.includes('pg_catalog.pg_class'));
  assert.ok(!l.some(n => n.endsWith('pg_stat_statements')));
  assert.equal(pick(at('select * from pg_catalog.pg_lo|'), 'pg_catalog.pg_locks').text, 'pg_locks');
});

// ---------------------------------------------------------------------------
// SQL Server
// ---------------------------------------------------------------------------

test('SQL Server: sys. lists the sys views and nothing else', () => {
  const l = labels(at('select * from sys.|', 'mssql'));
  for (const n of ['sys.objects', 'sys.tables', 'sys.indexes', 'sys.dm_exec_sessions', 'sys.database_principals']) {
    assert.ok(l.includes(n), n);
  }
  assert.ok(l.every(n => n.startsWith('sys.')), JSON.stringify(l));
  assert.ok(!l.includes('orders'));
});

test('SQL Server: FROM sys.dm_exec_ filters to the dm_exec_ objects', () => {
  const l = labels(at('SELECT * FROM sys.dm_exec_|', 'mssql'));
  assert.ok(l.length >= 5, JSON.stringify(l));
  assert.ok(l.every(n => n.startsWith('sys.dm_exec_')), JSON.stringify(l));
  assert.ok(l.includes('sys.dm_exec_requests'));
  assert.ok(l.includes('sys.dm_exec_query_stats'));
});

test('SQL Server: a dm function is a function row and goes in with (', () => {
  const it = pick(at('select * from sys.dm_exec_sql|', 'mssql'), 'sys.dm_exec_sql_text');
  assert.equal(it.type, 'function');
  assert.equal(it.text, 'dm_exec_sql_text(');
  const ph = pick(at('select * from sys.dm_db_index_p|', 'mssql'), 'sys.dm_db_index_physical_stats');
  assert.equal(ph.text, 'dm_db_index_physical_stats(');
  // A view stays a system row with no parens.
  const v = pick(at('select * from sys.dm_exec_sess|', 'mssql'), 'sys.dm_exec_sessions');
  assert.equal(v.type, 'system');
  assert.equal(v.text, 'dm_exec_sessions');
});

test('SQL Server: a full name typed bare goes in full', () => {
  const r = at('select * from sys|', 'mssql');
  assert.equal(pick(r, 'sys.objects').text, 'sys.objects');
  assert.equal(pick(r, 'sys.dm_exec_sql_text').text, 'sys.dm_exec_sql_text(');
});

test('SQL Server: INFORMATION_SCHEMA. lists its views in any case', () => {
  const l = labels(at('select * from INFORMATION_SCHEMA.|', 'mssql'));
  assert.ok(l.includes('INFORMATION_SCHEMA.TABLES'));
  assert.ok(l.every(n => n.startsWith('INFORMATION_SCHEMA.')), JSON.stringify(l));
  const low = labels(at('select * from information_schema.tab|', 'mssql'));
  assert.deepEqual(low.slice().sort(), ['INFORMATION_SCHEMA.TABLES', 'INFORMATION_SCHEMA.TABLE_CONSTRAINTS', 'INFORMATION_SCHEMA.TABLE_PRIVILEGES']);
});

// ---------------------------------------------------------------------------
// ClickHouse
// ---------------------------------------------------------------------------

test('ClickHouse: system. lists the system tables and nothing else', () => {
  const l = labels(at('select * from system.|', 'clickhouse'));
  for (const n of ['system.tables', 'system.parts', 'system.query_log', 'system.processes', 'system.merges']) {
    assert.ok(l.includes(n), n);
  }
  assert.equal(l.length, flat('clickhouse').filter(n => n.startsWith('system.')).length);
  assert.ok(!l.includes('orders'));
});

test('ClickHouse: the name after system. goes in bare', () => {
  assert.equal(pick(at('select * from system.que|', 'clickhouse'), 'system.query_log').text, 'query_log');
});

test('ClickHouse: information_schema. is offered too', () => {
  assert.ok(labels(at('select * from information_schema.|', 'clickhouse')).includes('information_schema.columns'));
});

test('ClickHouse: the tree has a System tables node', () => {
  const eng = W.qhEngine({ engine: 'ClickHouse' });
  assert.equal(eng.catalogLabel, 'System tables');
  assert.ok(Object.keys(eng.system).length > 0);
  assert.ok(flat('clickhouse').includes('system.query_log'));
});

// ---------------------------------------------------------------------------
// Athena
// ---------------------------------------------------------------------------

test('Athena: no system objects, and information_schema. opens nothing', () => {
  const eng = W.qhEngine({ engine: 'athena' });
  assert.equal(eng.catalogLabel, null);
  assert.deepEqual(eng.system, {});
  assert.deepEqual(W.qhSystemObjectNames('athena'), []);
  assert.equal(at('select * from information_schema.|', 'athena'), null);
});
