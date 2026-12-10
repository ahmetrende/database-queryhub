// Import data (2026-12-10, gap D1): the rules the dialog applies before it
// sends anything. The server checks all of them again (routes_imports.py).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const w = loadInto(bareWindow(), 'qh-data.jsx', 'qh-import.jsx');

const PG = { id: 'pg-main', name: 'pg-main', engine: 'PostgreSQL 16' };
const MS = { id: 'ms-main', name: 'ms-main', engine: 'SQL Server 2022' };
const DB = { id: 'app', name: 'app' };

test('the menu item shows only for a person who can import, on PostgreSQL', () => {
  assert.equal(w.qhImportCanShow({ canImport: true }, PG, DB), true);
  assert.equal(w.qhImportCanShow({ canImport: false }, PG, DB), false);
  assert.equal(w.qhImportCanShow({}, PG, DB), false);
  assert.equal(w.qhImportCanShow({ canImport: true }, MS, DB), false);
  // qhEngineId answers postgres for an unknown engine. Import must not.
  assert.equal(w.qhImportCanShow({ canImport: true }, { ...PG, engine: 'Unknown' }, DB), false);
  assert.equal(w.qhImportCanShow({ canImport: true }, PG, null), false);
});

test('a table name is one identifier, and the schema is always dba', () => {
  assert.match(w.qhImportTableError('public.users'), /schema is always dba/);
  assert.match(w.qhImportTableError(''), /table name/);
  assert.match(w.qhImportTableError('1abc'), /Start with a letter/);
  assert.match(w.qhImportTableError('a-b'), /letters, digits and underscores/);
  assert.match(w.qhImportTableError('x'.repeat(64)), /63/);
  assert.equal(w.qhImportTableError('people_2026'), '');
});

const preview = {
  uploadId: 'upl_0123456789abcdef', delimiter: 'semicolon',
  columns: [{ name: 'id', header: 'ID' }, { name: 'user_name', header: 'User Name' }],
};

test('a blank column name keeps the name from the file', () => {
  const b = w.qhImportBody({ preview, conn: PG, db: DB, table: ' people ', mode: 'new',
    names: ['', 'full_name'], types: ['', ''] });
  assert.deepEqual(b.columns, ['id', 'full_name']);
  assert.equal(b.table, 'people');
  assert.equal(b.connectionId, 'pg-main');
  assert.equal(b.databaseId, 'app');
  assert.equal(b.delimiter, 'semicolon');
  assert.equal('types' in b, false, 'no type set means an all-text table, as in Slack');
});

test('types go out for a new table only', () => {
  const s = { preview, conn: PG, db: DB, table: 'people', names: [], types: ['bigint', ''], unlogged: true };
  const fresh = w.qhImportBody({ ...s, mode: 'new' });
  assert.deepEqual(fresh.types, ['bigint', '']);
  assert.equal(fresh.unlogged, true);
  const existing = w.qhImportBody({ ...s, mode: 'existing' });
  assert.equal(existing.mode, 'existing');
  assert.equal('types' in existing, false);
  assert.equal(existing.unlogged, false);
});

test('the result line names the id, the rows and the table', () => {
  const t = w.qhImportDoneText({ id: 41, rowCount: 1200, table: 'dba.people', adminsNotified: true });
  assert.equal(t, 'Import #41 is waiting for approval in Slack: 1,200 rows into dba.people.');
  assert.match(w.qhImportDoneText({ id: 2, rowCount: 1, table: 'dba.t', adminsNotified: false }),
    /1 row into dba\.t\. No admin is active now/);
});

test('the build loads qh-import.jsx before qh-app.jsx, which renders the dialog', () => {
  const main = readFileSync(resolve(HERE, '..', 'src', 'main.jsx'), 'utf8');
  const a = main.indexOf("import './qh-import.jsx'");
  assert.ok(a > 0, 'main.jsx does not import qh-import.jsx');
  assert.ok(a < main.indexOf("import './qh-app.jsx'"));
  const html = readFileSync(resolve(HERE, '..', '..', 'QueryHub.html'), 'utf8');
  assert.ok(html.indexOf('src="qh-import.jsx"') > 0 && html.indexOf('src="qh-import.jsx"') < html.indexOf('src="qh-app.jsx"'));
});
