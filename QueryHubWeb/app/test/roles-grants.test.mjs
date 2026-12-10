// Roles and grants tab (2026-12-10, row 9.8).
//
//   * The pure rules: the GRANT/REVOKE builder per engine, identifier quoting,
//     the object list, the Copy text and the error sentences.
//   * The API path of rolesDetail.
//   * The wiring: the tree menus, the tab kind, the file tags.
//   * Mounted (jsdom): three tables, filters and sort, the builder, and "Open in
//     editor" that opens a tab and calls nothing else.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const HERE = dirname(fileURLToPath(import.meta.url));
const web = (file) => readFileSync(resolve(HERE, '..', '..', file), 'utf8');

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-roles-grants.jsx');

const PG_CONN = { id: 'pg-main', name: 'pg-main', engine: 'PostgreSQL 16', databases: [
  { id: 'orders', name: 'orders', tableRefs: [{ s: 'sales', n: 'orders' }, { s: 'sales', n: 'Order Lines' }, { s: 'audit', n: 'events' }] }] };
const MS_CONN = { id: 'ms-main', name: 'ms-main', engine: 'SQL Server 2022', databases: [
  { id: 'shop', name: 'shop', tableRefs: [{ s: 'Sales', n: 'Order Lines' }] }] };

function fixture(engine) {
  const pg = engine === 'postgres';
  return {
    engine, database: pg ? 'orders' : 'shop', fetchedAt: '2026-12-10T09:00:00Z',
    principals: [
      { name: 'app_rw', kind: 'user', login: true, sup: false, note: 'login', type: 'login role', attributes: ['login'] },
      { name: 'dba_admin', kind: 'user', login: true, sup: true, note: 'superuser', type: 'login role', attributes: ['superuser', 'login'] },
      { name: 'read"ers', kind: 'role', login: false, sup: false, note: 'group', type: 'group role', attributes: [] },
    ],
    memberships: [
      { role: 'read"ers', member: 'app_rw', grantor: 'dba_admin', admin: false },
      { role: 'read"ers', member: 'dba_admin', grantor: 'dba_admin', admin: true },
    ],
    privileges: [
      { grantee: 'read"ers', objectType: 'table', schema: 'sales', object: 'orders', column: null, privilege: 'SELECT', state: 'GRANT', grantable: false, grantor: 'dba_admin' },
      { grantee: 'app_rw', objectType: 'table', schema: 'sales', object: 'orders', column: null, privilege: 'UPDATE', state: 'DENY', grantable: false, grantor: 'dba_admin' },
      { grantee: 'app_rw', objectType: 'schema', schema: 'sales', object: null, column: null, privilege: 'USAGE', state: 'GRANT', grantable: true, grantor: 'dba_admin' },
    ],
    notes: pg ? ['An object with default privileges is not in the list. Its owner holds every privilege on it.'] : [],
    truncated: { principals: false, memberships: false, privileges: false },
  };
}

// ---------- pure rules ----------

test('PostgreSQL GRANT on a table quotes every identifier and keeps the privilege order', () => {
  const sql = pure.qhRgBuildSql('postgres', { action: 'GRANT', principal: 'read"ers', kind: 'table',
    schema: 'sales', table: 'Order Lines', privs: ['UPDATE', 'SELECT'], grantOption: true });
  assert.equal(sql, 'GRANT SELECT, UPDATE ON TABLE "sales"."Order Lines" TO "read""ers" WITH GRANT OPTION;');
});

test('PostgreSQL REVOKE, schema and all-tables forms, and no grant option on REVOKE', () => {
  assert.equal(pure.qhRgBuildSql('postgres', { action: 'REVOKE', principal: 'app_rw', kind: 'schema', schema: 'sales',
    privs: ['USAGE'], grantOption: true }), 'REVOKE USAGE ON SCHEMA "sales" FROM "app_rw";');
  assert.equal(pure.qhRgBuildSql('postgres', { action: 'GRANT', principal: 'app_rw', kind: 'allTables', schema: 'sales',
    privs: ['SELECT'] }), 'GRANT SELECT ON ALL TABLES IN SCHEMA "sales" TO "app_rw";');
});

test('SQL Server uses brackets, OBJECT:: and SCHEMA::, and doubles a closing bracket', () => {
  assert.equal(pure.qhRgBuildSql('mssql', { action: 'GRANT', principal: 'rep]orting', kind: 'table', schema: 'Sales',
    table: 'Order Lines', privs: ['VIEW DEFINITION', 'SELECT'] }),
    'GRANT SELECT, VIEW DEFINITION ON OBJECT::[Sales].[Order Lines] TO [rep]]orting];');
  assert.equal(pure.qhRgBuildSql('mssql', { action: 'REVOKE', principal: 'app_user', kind: 'schema', schema: 'Sales',
    privs: ['EXECUTE'] }), 'REVOKE EXECUTE ON SCHEMA::[Sales] FROM [app_user];');
  assert.deepEqual(pure.qhRgKinds('mssql'), ['table', 'schema'], 'SQL Server has no all-tables form');
});

test('the builder returns null while a part is missing or a privilege is not offered', () => {
  const base = { action: 'GRANT', principal: 'app_rw', kind: 'table', schema: 'sales', table: 'orders', privs: ['SELECT'] };
  assert.equal(pure.qhRgBuildSql('postgres', { ...base, principal: '' }), null);
  assert.equal(pure.qhRgBuildSql('postgres', { ...base, table: '' }), null);
  assert.equal(pure.qhRgBuildSql('postgres', { ...base, privs: [] }), null);
  // Free text is not a privilege: it is dropped, and with nothing left there is no SQL.
  assert.equal(pure.qhRgBuildSql('postgres', { ...base, privs: ['SELECT; DROP TABLE x'] }), null);
  assert.equal(pure.qhRgBuildSql('postgres', { ...base, kind: 'schema', privs: ['SELECT'] }), null);
  assert.equal(pure.qhRgBuildSql('clickhouse', base), null);
});

test('objects come from tableRefs, else from the schema cache, sorted', () => {
  const o = pure.qhRgObjects(PG_CONN.databases[0], null);
  assert.deepEqual(o.schemas, ['audit', 'sales']);
  assert.deepEqual(o.tables.map(t => t.schema + '.' + t.name), ['audit.events', 'sales.Order Lines', 'sales.orders']);
  const fromCache = pure.qhRgObjects({ id: 'x' }, { tables: { 'hr.staff': { schema: 'hr' }, staff: { schema: 'hr' } } });
  assert.deepEqual(fromCache.tables, [{ schema: 'hr', name: 'staff' }]);
});

test('Copy text is tab-separated, skips the actions column and flattens tabs', () => {
  const tsv = pure.qhRgTsv(pure.QH_RG_MEMBER_COLS, [{ role: 'r\t1', member: 'm', grantor: null, admin: true }]);
  assert.equal(tsv, 'Role\tMember\tGranted by\tAdmin option\nr 1\tm\t\tYes');
  assert.ok(!pure.qhRgTsv(pure.QH_RG_PRINCIPAL_COLS, []).endsWith('\t'));
});

test('error sentences: 501 keeps the server text, 403 names the role', () => {
  assert.equal(pure.qhRgErrorText({ status: 501, message: 'Roles and grants are not available for this engine.' }),
    'Roles and grants are not available for this engine.');
  assert.equal(pure.qhRgErrorText({ status: 403 }), 'Only a super-admin can see roles and grants.');
  assert.match(pure.qhRgErrorText({ status: 503, message: 'down' }), /^Could not load roles and grants\. down$/);
});

// ---------- API path ----------

test('rolesDetail calls GET /api/connections/{conn}/roles with detail and the database', async () => {
  const win = bareWindow();
  const urls = [];
  win.fetch = async (url, o) => { urls.push([url, (o && o.method) || 'GET']); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; };
  const api = loadInto(win, 'qh-api.jsx').qhApi;
  await api.rolesDetail('pg main', 'or/ders');
  await api.rolesDetail('pg-main');
  assert.deepEqual(urls, [
    ['/api/connections/pg%20main/roles?detail=1&database=or%2Fders', 'GET'],
    ['/api/connections/pg-main/roles?detail=1', 'GET'],
  ]);
});

// ---------- wiring ----------

test('the tree menus, the tab and the file are wired', () => {
  const panels = web('qh-panels.jsx');
  assert.match(panels, /setMenu\(\{ x: p\.x, y: p\.y, rolesOf: c \}\)/);
  assert.match(panels, /isSuper && onOpenRoles && menu\.db && <button/);
  assert.match(panels, /<SchemaTree [^>]*onOpenRoles=\{onOpenRoles\}/);
  const app = web('qh-app.jsx');
  assert.match(app, /onOpenRoles=\{isSuper \? openRoles : undefined\}/);
  assert.match(app, /isRoles \? \(\s*<RolesGrantsPage /);
  assert.match(app, /onOpenSql=\{openSqlOn\}/);
  assert.match(web('QueryHub.html'), /<script type="text\/babel" src="qh-roles-grants\.jsx"><\/script>/);
  assert.match(web('app/src/main.jsx'), /import '\.\/qh-roles-grants\.jsx';/);
});

// ---------- mounted ----------

function mount(props, api) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage', 'location', 'history']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  win.qhApi = api;
  loadInto(win, 'qh-data.jsx', 'qh-table.jsx', 'qh-roles-grants.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.RolesGrantsPage, props)));
  const doc = win.document;
  const all = (sel) => [...doc.querySelectorAll(sel)];
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const pick = (label, value) => {
    const sel = doc.querySelector('select[aria-label="' + label + '"]');
    sel.value = value;
    React.act(() => sel.dispatchEvent(new win.Event('change', { bubbles: true })));
  };
  const check = (text) => click(all('.qh-rg-priv').find(l => l.textContent === text).querySelector('input'));
  const sql = () => doc.querySelector('.qh-rg-sql').textContent;
  return { win, doc, all, flush, click, pick, check, sql };
}

// Every method other than rolesDetail fails the test: the page must not run,
// submit or draft anything.
function apiFor(calls, fail) {
  return new Proxy({}, { get: (_, name) => (...args) => {
    calls.push([name, ...args]);
    if (name !== 'rolesDetail') throw new Error('unexpected API call ' + String(name));
    if (fail) return Promise.reject(fail);
    return Promise.resolve(fixture(args[0] === 'ms-main' ? 'mssql' : 'postgres'));
  } });
}

test('PostgreSQL: three tables render, filter and sort', opts, async () => {
  const calls = [];
  const m = mount({ conn: 'pg-main', db: 'orders', connObj: PG_CONN, onOpenSql: () => {} }, apiFor(calls));
  await m.flush();
  assert.deepEqual(calls, [['rolesDetail', 'pg-main', 'orders']]);
  assert.equal(m.all('table.qh-rg-principals tbody tr').length, 3);
  assert.equal(m.all('table.qh-rg-members tbody tr').length, 2);
  assert.equal(m.all('table.qh-rg-privileges tbody tr').length, 3);
  assert.match(m.doc.body.textContent, /default privileges is not in the list/);
  assert.equal(m.doc.querySelector('tr[data-principal="dba_admin"] .qh-rg-sup').textContent, 'Yes');
  assert.equal(m.all('.qh-rg-deny').map(e => e.textContent).join(','), 'DENY');
  // Sort the privileges by grantee: A to Z first.
  m.click(m.all('table.qh-rg-privileges .qh-st-sort').find(b => b.textContent === 'Grantee'));
  assert.deepEqual(m.all('table.qh-rg-privileges tbody tr').map(r => r.getAttribute('data-grantee')),
    ['app_rw', 'app_rw', 'read"ers']);
  assert.equal(m.all('.qh-rg-copy').length, 3);
});

test('the builder writes the SQL and Open in editor opens a tab, nothing runs', opts, async () => {
  const calls = [], opened = [];
  const m = mount({ conn: 'pg-main', db: 'orders', connObj: PG_CONN, onOpenSql: (x) => opened.push(x) }, apiFor(calls));
  await m.flush();
  const open = () => m.doc.querySelector('.qh-rg-open');
  assert.equal(open().disabled, true, 'no SQL before the parts are picked');
  assert.match(m.sql(), /^-- Pick a principal/);
  // "Use" on the third principal (read"ers) puts it in the builder.
  m.click(m.all('.qh-rg-use')[2]);
  assert.equal(m.doc.querySelector('select[aria-label="Principal"]').value, 'read"ers');
  m.pick('Schema', 'sales');
  m.pick('Table', 'Order Lines');
  m.check('SELECT');
  m.check('INSERT');
  assert.equal(m.sql(), 'GRANT SELECT, INSERT ON TABLE "sales"."Order Lines" TO "read""ers";');
  m.pick('Action', 'REVOKE');
  assert.equal(m.doc.querySelector('input[aria-label="WITH GRANT OPTION"]').disabled, true);
  assert.equal(m.sql(), 'REVOKE SELECT, INSERT ON TABLE "sales"."Order Lines" FROM "read""ers";');
  m.click(open());
  assert.deepEqual(opened, [{ conn: 'pg-main', db: 'orders',
    sql: 'REVOKE SELECT, INSERT ON TABLE "sales"."Order Lines" FROM "read""ers";' }]);
  assert.deepEqual(calls.map(c => c[0]), ['rolesDetail'], 'only the read went to the server');
});

test('SQL Server: the builder offers its own privileges and brackets', opts, async () => {
  const m = mount({ conn: 'ms-main', db: 'shop', connObj: MS_CONN, onOpenSql: () => {} }, apiFor([]));
  await m.flush();
  const privs = m.all('.qh-rg-priv').map(l => l.textContent);
  assert.ok(privs.includes('VIEW DEFINITION') && !privs.includes('TRUNCATE'));
  m.pick('Principal', 'app_rw');
  m.pick('Schema', 'Sales');
  m.pick('Table', 'Order Lines');
  m.check('SELECT');
  assert.equal(m.sql(), 'GRANT SELECT ON OBJECT::[Sales].[Order Lines] TO [app_rw];');
});

test('a 501 shows the server sentence and no table', opts, async () => {
  const err = Object.assign(new Error('Roles and grants are not available for this engine.'), { status: 501 });
  const m = mount({ conn: 'ch-main', db: 'logs', connObj: { id: 'ch-main', engine: 'ClickHouse', databases: [] } }, apiFor([], err));
  await m.flush();
  assert.equal(m.doc.querySelector('[role="alert"]').firstChild.textContent,
    'Roles and grants are not available for this engine.');
  assert.equal(m.all('table').length, 0);
});
