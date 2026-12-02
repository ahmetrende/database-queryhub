// The standard table on the connection list and on the database grid of one
// connection (the standard table, 2026-12-02). The tests mount the real
// ConnectionsView:
//
//   1. a sort never moves a replica away from its primary
//   2. a filter that hides the primary keeps the replica, alone
//   3. the select-all box in the head picks only the rows shown
//   4. the database grid opens sorted by name and sorts on a header click
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, jsdomOpts } from './_mount.mjs';

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx',
  'qh-admin-data.jsx', 'qh-admin-effective.jsx', 'qh-admin-access.jsx'];

const conn = (id, name, extra) => ({ id, name, engine: 'PostgreSQL', env: 'production', enabled: true, host: 'h.example.internal', port: 5432,
  defaultDatabase: 'd', databases: [], owners: [], tags: { provider: 'aws' }, health: { ok: true }, ...extra });

// The server order: enabled first, then by alias. The replica arrives after
// a connection that is not its primary.
const LIST = [
  conn('c1', 'orders-main'),
  conn('c2', 'billing-main'),
  conn('c3', 'orders-r1', { replicaOf: 'orders-main' }),
  conn('c4', 'zeta-main', { enabled: false }),
];

async function mountConns(list) {
  const p = page(FILES, { url: 'https://localhost/#admin/conns', prep: (win) => {
    win.confirm = () => { throw new Error('window.confirm must not be used'); };
    win.qhApi = { adminConnectionOwners: () => Promise.resolve({ owners: [], approvers: [], teams: [], maxTier: 'RO' }) };
  } });
  const st = { endpointReqs: [], connectionRows: list, connections: list, pushToast: () => {},
    setConnectionEnabled: () => {}, removeConnection: () => {}, bulkConnections: () => Promise.resolve({}) };
  await p.render(p.React.createElement(p.win.ConnectionsView, { st, user: { name: 'Example Admin', role: 'super' } }));
  await p.flush();
  return p;
}

const names = (p) => p.all('.qh-conntable tbody .qh-conn-namecell b').map(b => b.textContent);
const sortBtn = (p, scope, label) => {
  const b = p.all(scope + ' thead button.qh-st-sort').find(x => x.querySelector('span').textContent === label);
  assert.ok(b, 'no sort button for "' + label + '"');
  return b;
};
function typeInto(p, el, value) {
  const set = Object.getOwnPropertyDescriptor(p.win.HTMLInputElement.prototype, 'value').set;
  return p.React.act(() => { set.call(el, value); el.dispatchEvent(new p.win.Event('input', { bubbles: true })); });
}
const filterBox = (p, label) => {
  const el = p.doc.querySelector('.qh-conntable thead input[aria-label="Filter ' + label + '"]');
  assert.ok(el, 'no filter box for "' + label + '"');
  return el;
};
const headCheck = (p) => p.doc.querySelector('.qh-conntable thead .qh-conn-selcol input[type=checkbox]');
const barText = (p) => (p.doc.querySelector('.qh-connbulk-n') || {}).textContent || '';

// ---------- 1 and 2: the replica stays under its primary ----------

test('connections: the server order stays until a header click, and the replica sits under its primary', jsdomOpts, async () => {
  const p = await mountConns(LIST);
  assert.deepEqual(names(p), ['orders-main', 'orders-r1', 'billing-main', 'zeta-main'], 'no default sort');
  await p.click(sortBtn(p, '.qh-conntable', 'Connection'));
  assert.deepEqual(names(p), ['billing-main', 'orders-main', 'orders-r1', 'zeta-main']);
  await p.click(sortBtn(p, '.qh-conntable', 'Connection'));
  assert.deepEqual(names(p), ['zeta-main', 'orders-main', 'orders-r1', 'billing-main'], 'Z to A: the replica still follows its primary');
  await p.click(sortBtn(p, '.qh-conntable', 'Connection'));
  assert.deepEqual(names(p), ['orders-main', 'orders-r1', 'billing-main', 'zeta-main'], 'the third click returns to the server order');
});

test('connections: a Status sort that puts the replica last still keeps it under its primary', jsdomOpts, async () => {
  const p = await mountConns(LIST);
  await p.click(sortBtn(p, '.qh-conntable', 'Status'));
  // disabled < enabled < in rotation: the replica sorts last on its own.
  assert.deepEqual(names(p), ['zeta-main', 'orders-main', 'orders-r1', 'billing-main']);
});

test('connections: a filter that hides the primary keeps the replica as its own row', jsdomOpts, async () => {
  const p = await mountConns(LIST);
  await typeInto(p, filterBox(p, 'Connection'), 'r1');
  assert.deepEqual(names(p), ['orders-r1']);
  assert.match(p.doc.querySelector('.qh-st-note').textContent, /^1 of 4 connections pass the column filters\./);
  await typeInto(p, filterBox(p, 'Connection'), 'nothing-matches');
  assert.deepEqual(names(p), []);
  assert.ok(p.doc.querySelector('.qh-conntable .qh-st-nomatch'), 'the no-match row shows');
});

// ---------- 3: select-all picks only the rows shown ----------

test('connections: the head box selects the rows shown and keeps the hidden picks', jsdomOpts, async () => {
  const p = await mountConns(LIST);
  await typeInto(p, filterBox(p, 'Connection'), 'orders');
  assert.equal(headCheck(p).getAttribute('aria-label'), 'Select all 2 connections shown');
  await p.click(headCheck(p));
  assert.equal(barText(p), '2 selected');
  assert.equal(headCheck(p).checked, true);
  assert.equal(headCheck(p).getAttribute('aria-label'), 'Deselect every connection shown');

  await typeInto(p, filterBox(p, 'Connection'), 'billing');
  assert.equal(barText(p), '2 selected · 2 hidden by the filter');
  assert.equal(headCheck(p).checked, false);
  assert.equal(headCheck(p).getAttribute('aria-label'), 'Select all 1 connections shown');
  await p.click(headCheck(p));
  assert.equal(barText(p), '3 selected · 2 hidden by the filter');
  await p.click(headCheck(p));
  assert.equal(barText(p), '2 selected · 2 hidden by the filter', 'deselect takes off only the rows shown');

  await typeInto(p, filterBox(p, 'Connection'), '');
  assert.equal(barText(p), '2 selected');
  assert.ok(p.doc.querySelector('.qh-conntable thead .qh-conn-selcol .qh-qcheck-box.is-some'), 'some rows picked: the box shows a dash');
});

test('connections: the read-only list has no select column', jsdomOpts, async () => {
  const p = page(FILES, { url: 'https://localhost/#admin/conns', prep: (win) => {
    win.qhApi = { adminConnectionOwners: () => Promise.resolve({ owners: [], approvers: [], teams: [], maxTier: 'RO' }) };
  } });
  const st = { endpointReqs: [], connectionRows: LIST, connections: LIST, pushToast: () => {} };
  await p.render(p.React.createElement(p.win.ConnectionsView, { st, user: { name: 'Example Dba', role: 'dba' }, readOnly: true }));
  await p.flush();
  assert.equal(p.doc.querySelector('.qh-conntable thead .qh-conn-selcol'), null);
  assert.equal(p.all('.qh-conntable thead .qh-st-hr th').length, 7);
});

// ---------- 4: the database grid ----------

test('database grid: it opens sorted by name, sorts by a header and filters by name', jsdomOpts, async () => {
  const dbs = [
    { id: 'd1', name: 'orders', tables: 5, rows: 100, bytes: 2048, syncedAt: '2026-12-01T10:00:00Z' },
    { id: 'd2', name: 'audit', tables: 12, rows: 9000, bytes: 4096, syncedAt: '2026-12-01T10:00:00Z' },
    { id: 'd3', name: 'billing', tables: 1, rows: null, bytes: null, syncedAt: null },
  ];
  const p = await mountConns([conn('c1', 'orders-main', { databases: dbs })]);
  const toggle = p.doc.querySelector('.qh-conn-dbtoggle');
  assert.ok(toggle, 'three databases show a toggle');
  await p.click(toggle);
  const grid = () => p.all('.qh-conn-dbgrid tbody tr td:first-child').map(td => td.textContent);
  assert.deepEqual(grid(), ['audit', 'billing', 'orders'], 'sorted by name at first');
  assert.equal(p.doc.querySelector('.qh-conn-dbgrid thead th').getAttribute('aria-sort'), 'ascending');

  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Database'));
  assert.deepEqual(grid(), ['orders', 'billing', 'audit'], 'a click on Database only turns the order');
  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Database'));
  assert.deepEqual(grid(), ['audit', 'billing', 'orders']);

  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Tables'));
  assert.deepEqual(grid(), ['audit', 'orders', 'billing'], 'numbers sort large first');
  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Tables'));
  assert.deepEqual(grid(), ['billing', 'orders', 'audit']);
  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Tables'));
  assert.deepEqual(grid(), ['audit', 'billing', 'orders'], 'the third click returns to the name sort');

  await p.click(sortBtn(p, '.qh-conn-dbgrid', 'Catalog synced'));
  assert.equal(grid()[2], 'billing', 'a database never synced sorts last');

  const box = p.doc.querySelector('.qh-conn-dbgrid thead input[aria-label="Filter Database"]');
  assert.ok(box, 'the Database column has a text box');
  await typeInto(p, box, 'bill');
  assert.deepEqual(grid(), ['billing']);
  await typeInto(p, box, 'none');
  assert.ok(p.doc.querySelector('.qh-conn-dbgrid .qh-st-nomatch'), 'the grid says no row passes');
  assert.deepEqual(names(p), ['orders-main'], 'the grid filter does not touch the connection list');
});
