// Shift+Alt+Q (qhQualifyNames): where a query block ends, and which names in it
// are no columns. A review of the IdP port found these faults, and the classic
// editor had each of them:
//   * a SELECT with no FROM read the FROM of a later statement (T-SQL batch).
//   * the column scan ran on into ON CONFLICT, RETURNING, ON DUPLICATE KEY,
//     the next branch of a UNION and the next T-SQL statement.
//   * a date part or a type argument (`extract(year from x)`, `DATEADD(day, …)`,
//     T-SQL `CONVERT(date, x)`) got a relation.
//   * the ORDER BY of a UNION got the relation of the last branch.
//   * the alias of a T-SQL `alias = expr` item got a relation.
//   * a ClickHouse join word (`ANY LEFT JOIN`) read as a table alias.
//   * the name after `DISTINCT ON (a)` or `TOP 10` read as an implicit alias.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

// Builds the classic catalog maps from (schema, name, columns) triples.
function catalog(rels) {
  const sch = { tables: [], qualify: {}, tableCols: {}, tableColsQ: {} };
  const seen = {};
  for (const [s, n, cols] of rels) {
    sch.tableColsQ[s + '.' + n] = cols;
    seen[n] = (seen[n] || 0) + 1;
    if (seen[n] === 1) {
      sch.tables.push(n);
      sch.qualify[n] = s + '.' + n;
      sch.tableCols[n] = cols;
    } else {
      sch.qualify[n] = null;   // two schemas: the server picks
    }
  }
  return sch;
}

const SCHEMA = catalog([
  ['public', 'users', ['id', 'name', 'active']],
  ['sales', 'orders', ['id', 'user_id', 'total', 'created_at']],
  ['a', 'audit', ['id']],
  ['b', 'audit', ['id']],
]);
const DBO = catalog([
  ['dbo', 'users', ['id', 'name', 'year', 'day', 'date']],
  ['sales', 'orders', ['id', 'user_id', 'total']],
]);
const UPSERT = catalog([
  ['public', 'staging', ['id', 'v', 'ok']],
  ['public', 't', ['id', 'v']],
]);

const qualified = (sql, eng = 'postgres', sch = SCHEMA) => {
  const r = W.qhQualifyNames(sql, sch, eng);
  return { text: W.qhApplyEdits(sql, r.edits, 0).text, tables: r.tables, columns: r.columns, twice: r.twice.join(',') };
};
const text = (sql, eng, sch) => qualified(sql, eng, sch).text;

test('a SELECT with no FROM reads no FROM of a later statement', () => {
  assert.deepEqual(qualified('SELECT 1\nGO\nSELECT name FROM users', 'mssql', DBO),
    { text: 'SELECT 1\nGO\nSELECT users.name FROM dbo.users', tables: 1, columns: 1, twice: '' });
  assert.equal(text('DECLARE @n int SELECT @n = 5 SELECT id FROM users', 'mssql', DBO),
    'DECLARE @n int SELECT @n = 5 SELECT users.id FROM dbo.users');
  assert.equal(text('SELECT name FROM users SELECT total FROM orders', 'mssql', DBO),
    'SELECT users.name FROM dbo.users SELECT orders.total FROM sales.orders');
});

test('a date part or a type argument stays, even when a column has that name', () => {
  assert.equal(text('select extract(year from created_at), name from users u', 'postgres', DBO),
    'select extract(year from created_at), u.name from dbo.users u');
  assert.equal(text('SELECT DATEADD(day, 1, date), DATEPART(year, date), CONVERT(date, name) FROM users', 'mssql', DBO),
    'SELECT DATEADD(day, 1, users.date), DATEPART(year, users.date), CONVERT(date, users.name) FROM dbo.users');
});

test('MySQL DATE_ADD, DATE_SUB and DATEDIFF take a value first', () => {
  assert.equal(text('select date_add(created_at, interval 1 day), datediff(created_at, now()) from orders', 'mysql'),
    'select date_add(orders.created_at, interval 1 day), datediff(orders.created_at, now()) from sales.orders');
  // TIMESTAMPDIFF takes the unit first in MySQL too.
  assert.equal(text('select timestampdiff(day, created_at, now()) from orders', 'mysql',
    catalog([['sales', 'orders', ['day', 'created_at']]])),
  'select timestampdiff(day, orders.created_at, now()) from sales.orders');
});

test('the ORDER BY of a UNION reads the output names', () => {
  assert.equal(text('select name from users union select name from users2 order by name'),
    'select users.name from public.users union select name from users2 order by name');
  assert.equal(text('select id from users union all select id from orders order by id limit 5'),
    'select users.id from public.users union all select orders.id from sales.orders order by id limit 5');
  assert.equal(text('select name from users union (select total from orders) order by name'),
    'select users.name from public.users union (select orders.total from sales.orders) order by name');
  assert.equal(text('select name from users except select total from orders order by name'),
    'select users.name from public.users except select orders.total from sales.orders order by name');
});

test('the alias of a T-SQL `alias = expr` item stays', () => {
  assert.equal(text('SELECT total = SUM(total), user_id FROM orders', 'mssql', DBO),
    'SELECT total = SUM(total), orders.user_id FROM sales.orders');
  assert.equal(text('SELECT n = u.name FROM users u WHERE id = 1', 'mssql', DBO),
    'SELECT n = u.name FROM dbo.users u WHERE u.id = 1');
});

test('ON CONFLICT, RETURNING and ON DUPLICATE KEY belong to the INSERT', () => {
  assert.equal(text('INSERT INTO t (id, v) SELECT id, v FROM staging WHERE ok ON CONFLICT (id) DO UPDATE SET v = EXCLUDED.v', 'postgres', UPSERT),
    'INSERT INTO t (id, v) SELECT staging.id, staging.v FROM public.staging WHERE staging.ok ON CONFLICT (id) DO UPDATE SET v = EXCLUDED.v');
  assert.equal(text('INSERT INTO t (id) SELECT id FROM staging s WHERE ok RETURNING id', 'postgres', UPSERT),
    'INSERT INTO t (id) SELECT s.id FROM public.staging s WHERE s.ok RETURNING id');
  assert.equal(text('INSERT INTO t (id, v) SELECT id, v FROM staging WHERE ok ON DUPLICATE KEY UPDATE v = VALUES(v)', 'mysql', UPSERT),
    'INSERT INTO t (id, v) SELECT staging.id, staging.v FROM public.staging WHERE staging.ok ON DUPLICATE KEY UPDATE v = VALUES(v)');
  // With no WHERE, the FROM list ends at ON CONFLICT too.
  assert.equal(text('INSERT INTO t (id) SELECT id FROM staging ON CONFLICT (id) DO NOTHING', 'postgres', UPSERT),
    'INSERT INTO t (id) SELECT staging.id FROM public.staging ON CONFLICT (id) DO NOTHING');
});

test('a T-SQL batch with no semicolons ends the block at the next statement', () => {
  assert.equal(text('SELECT name FROM users WHERE id = 5\nDELETE FROM orders WHERE id = 7', 'mssql', DBO),
    'SELECT users.name FROM dbo.users WHERE users.id = 5\nDELETE FROM orders WHERE id = 7');
  assert.equal(text('SELECT name FROM users WHERE id = 5\nUPDATE orders SET total = 0 WHERE id = 7', 'mssql', DBO),
    'SELECT users.name FROM dbo.users WHERE users.id = 5\nUPDATE orders SET total = 0 WHERE id = 7');
  assert.equal(text('SELECT name FROM users\nGO\nUPDATE orders SET total = 0 WHERE id = 7', 'mssql', DBO),
    'SELECT users.name FROM dbo.users\nGO\nUPDATE orders SET total = 0 WHERE id = 7');
  assert.equal(text('SELECT name FROM users\nIF @x = 1 PRINT id', 'mssql', DBO),
    'SELECT users.name FROM dbo.users\nIF @x = 1 PRINT id');
  assert.deepEqual(qualified('SELECT @n = 5 DELETE FROM orders WHERE id = 7', 'mssql', DBO),
    { text: 'SELECT @n = 5 DELETE FROM orders WHERE id = 7', tables: 0, columns: 0, twice: '' });
});

test('IF( stays a function in MySQL and ClickHouse', () => {
  assert.equal(text("select if(active, name, 'x') from users", 'mysql'),
    "select if(users.active, users.name, 'x') from public.users");
  assert.equal(text("select if(active, name, 'x') from users", 'clickhouse'),
    "select if(users.active, users.name, 'x') from public.users");
});

test('the column after DISTINCT ON (...) and after TOP n gets its relation', () => {
  assert.equal(text('select distinct on (name) name, active from users order by name, active'),
    'select distinct on (users.name) users.name, users.active from public.users order by users.name, users.active');
  assert.equal(text('SELECT TOP 10 name, id FROM users', 'mssql', DBO), 'SELECT TOP 10 users.name, users.id FROM dbo.users');
  assert.equal(text('SELECT TOP (10) name FROM users', 'mssql', DBO), 'SELECT TOP (10) users.name FROM dbo.users');
  // A real implicit alias still stays: `count(*) n`, `1 a`.
  assert.equal(text('select count(*) n, 1 a from users order by n, a'), 'select count(*) n, 1 a from public.users order by n, a');
});

test('a ClickHouse join word is no table alias', () => {
  const out = text('select name, total from users any left join orders on users.id = orders.user_id', 'clickhouse');
  assert.equal(out.includes('any.'), false, out);
});

test('the column list of a SELECT with no FROM offers no columns of a later statement', () => {
  const sch = catalog([['dbo', 'users', ['id', 'name']]]);
  assert.equal(W.qhColumnList('SELECT \nSELECT name FROM users', 7, sch, 'mssql'), null);
  const own = W.qhColumnList('SELECT  FROM users', 7, sch, 'mssql');
  assert.deepEqual(own.items.filter((x) => x.type === 'column').map((x) => x.label), ['id', 'name']);
});
