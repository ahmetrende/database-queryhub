// A data type position lists the types (Devart A2, gap plan PR-9, 2026-12-11).
import test from 'node:test';
import assert from 'node:assert/strict';
import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
const S = { tables: ['ticket'], columns: ['tier'], dbs: [], functions: ['tick_fn'], functionKind: { tick_fn: 'function' },
            types: [{ s: 'app', n: 'ticket_state' }] };
const at = (sql, eng = 'postgres', schema = S) => W.qhBuildSuggest(sql, sql.length, schema, eng);
const labels = (r) => (r ? r.items.map(i => i.label) : []);
const words = (sql) => W.qhSuggestTokens(sql).words;
const slot = (sql, eng = 'postgres') => W.qhTypeSlot(words(sql + 'x'), eng);

test('the type positions of each engine', () => {
  assert.equal(slot('select a::'), true);
  assert.equal(slot('select a::', 'clickhouse'), true);
  assert.equal(slot('select a::', 'mssql'), false);
  for (const eng of ['postgres', 'mssql', 'clickhouse', 'athena']) assert.equal(slot('select cast(a as ', eng), true, eng);
  assert.equal(slot('select try_cast(a as ', 'mssql'), true);
  assert.equal(slot('select cast((select 1) as ', 'postgres'), true);
  assert.equal(slot('select cast(a + (b) as ', 'postgres'), true);
  assert.equal(slot('select a as '), false, 'a column alias');
  assert.equal(slot('select cast(a, (select b as '), false, 'an AS in a nested paren');
  assert.equal(slot('select convert(', 'mssql'), true);
  assert.equal(slot('declare @v ', 'mssql'), true);
  assert.equal(slot('declare @v as ', 'mssql'), true);
  assert.equal(slot('declare @a int, @b ', 'mssql'), true);
  assert.equal(slot('create table t (id '), true);
  assert.equal(slot('create table t (id int, name '), true);
  assert.equal(slot('create table t (id int default (1), n '), true);
  assert.equal(slot('create table t (id int, constraint '), false);
  assert.equal(slot('create table t (id int check (a '), false, 'inside CHECK');
  assert.equal(slot('create table t as select a '), false);
  assert.equal(slot('alter table t add c '), true);
  assert.equal(slot('alter table t add column if not exists c '), true);
  assert.equal(slot('alter table t add constraint '), false);
  assert.equal(slot('alter table t alter column c type '), true);
  assert.equal(slot('alter table t alter column c set data type '), true);
  assert.equal(slot('alter table t alter column c ', 'mssql'), true);
  assert.equal(slot('alter table t alter column c ', 'postgres'), false);
  assert.equal(slot('select * from t where a '), false);
});

test('a type position lists the catalog types, then the engine types', () => {
  const l = labels(at('select a::ti'));
  assert.deepEqual(l.slice(0, 1), ['ticket_state']);
  assert.ok(l.includes('TIME') && l.includes('TIMESTAMPTZ'));
  assert.ok(!l.includes('ticket') && !l.includes('tier') && !l.includes('tick_fn'), 'no table, column or function');
});

test('each engine has its own types, ClickHouse as written', () => {
  assert.ok(labels(at('select cast(a as uin', 'clickhouse', { tables: [], columns: [], dbs: [] })).includes('UInt64'));
  const ms = labels(at('select cast(a as nvar', 'mssql', { tables: [], columns: [], dbs: [] }));
  assert.deepEqual(ms, ['NVARCHAR']);
  assert.ok(labels(at('select cast(a as dou', 'athena', { tables: [], columns: [], dbs: [] })).includes('DOUBLE'));
  assert.ok(labels(at('create table t (a dou', 'postgres', { tables: [], columns: [], dbs: [] })).includes('DOUBLE PRECISION'));
});

test('the list selects: a type is no new name', () => {
  const r = at('select cast(a as int');
  assert.equal(r.soft, undefined);
  assert.equal(r.items[r.sel].label, 'INT', 'the exact type is selected');
});

test('the editor schema carries the catalog types', () => {
  assert.match(web('qh-app.jsx'), /snippets: userSnippets(, \w+)*, types(, \w+)* \};/);
});
