// One owner team per connection, and database overrides (2026-12-04).
//
//   1. the pure helpers of qh-admin-access.jsx: the team label, the owner of
//      one database, the database rows, the Owner cell, the approver scope
//      and the result line
//   2. the role scope text of qh-admin-data.jsx
//   3. the client calls of qh-api.jsx: paths and bodies
//   4. the mock: seeded branches and the rules of the write calls
//   5. the Owners dialog, mounted: inherited text, the picker choices, save
//      on change, and the confirm before "No owner"
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { transformSync } from 'esbuild';

import { bareWindow, loadInto } from './_load.mjs';
import { page, jsdomOpts } from './_mount.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-data.jsx', 'qh-admin-access.jsx');

const T1 = { id: '1', name: 'team-one', displayName: 'Team One', leads: ['Lead One'] };
const T2 = { id: '2', name: 'team-two', displayName: 'Team Two', leads: [] };
const T3 = { id: '3', name: 'team-three', displayName: 'Team Three', leads: ['Lead Three'] };

// ---------- 1: pure helpers ----------

test('team label: the leads in brackets, or no lead', () => {
  assert.equal(W.qhOwnTeamLabel(T1), 'Team One (Lead One)');
  assert.equal(W.qhOwnTeamLabel(T2), 'Team Two (no lead)');
  assert.equal(W.qhOwnTeamLabel({ id: 4, name: 'team-four', leads: [{ id: 'U0EXAMPLE001', name: 'Lead A' }, 'Lead B'] }), 'team-four (Lead A, Lead B)');
  assert.equal(W.qhOwnTeamLabel(null), '');
});

test('database owner: an override wins, else the connection owner, else no owner', () => {
  const conn = { owners: [T1], databaseOwners: [{ database: 'kyc', team: T2, syncedFrom: null }] };
  const kyc = W.qhDbEffectiveOwner(conn, 'kyc');
  assert.equal(kyc.inherited, false);
  assert.equal(W.qhDbOwnerText(kyc), 'Team Two');
  const main = W.qhDbEffectiveOwner(conn, 'main');
  assert.equal(main.inherited, true);
  assert.equal(W.qhDbOwnerText(main), 'Team One (connection owner)');
  assert.equal(W.qhDbOwnerText(W.qhDbEffectiveOwner({ owners: [] }, 'main')), 'No owner');
  assert.equal(W.qhDbOwnerText(W.qhDbEffectiveOwner({ owners: [T1, T3] }, 'main')), 'Team One, Team Three (connection owners)');
  assert.equal(W.qhDbOwnerText(W.qhDbEffectiveOwner({}, 'main')), 'No owner');
});

test('database rows: the catalog first, then overrides that the catalog does not list', () => {
  const rows = W.qhDbOwnerRows(['a', { name: 'b' }], [{ database: 'b' }, { database: 'old' }]);
  assert.deepEqual(rows.map(r => [r.database, r.inCatalog]), [['a', true], ['b', true], ['old', false]]);
  assert.deepEqual(W.qhDbOwnerRows(null, null), []);
});

test('Owner cell: the count of overrides and a hover text that names each one', () => {
  const two = W.qhConnOwnerLabel({ owners: [T1], databaseOwners: [{ database: 'kyc', team: T2 }, { database: 'x', team: T3 }] });
  assert.equal(two.more, '+2 database overrides');
  assert.equal(two.title, 'kyc: Team Two\nx: Team Three');
  assert.equal(two.owners.length, 1);
  assert.equal(W.qhConnOwnerLabel({ owners: [], databaseOwners: [{ database: 'kyc', team: T2 }] }).more, '+1 database override');
  assert.equal(W.qhConnOwnerLabel({ owners: [T1] }).more, '');
  assert.equal(W.qhConnOwnerLabel({ replicaOf: 'main', owners: [T1], databaseOwners: [{ database: 'kyc', team: T2 }] }).overrides, 0);
});

test('approver scope: all databases, all except some, or only one', () => {
  assert.equal(W.qhApproverScope({ name: 'A', database: null, exceptDatabases: [] }), 'all databases');
  assert.equal(W.qhApproverScope({ name: 'A', exceptDatabases: ['kyc', 'x'] }), 'all databases except kyc, x');
  assert.equal(W.qhApproverScope({ name: 'A', database: 'kyc', exceptDatabases: [] }), 'only kyc');
  assert.equal(W.qhApproverScope(null), 'all databases');
});

test('result line: added, changed, revoked, removed overrides, notes and warnings', () => {
  const r = {
    approvers: [{ name: 'Lead Three', maxTier: 'RO', database: 'kyc', exceptDatabases: [] },
      { name: 'Lead One', maxTier: 'RO', database: null, exceptDatabases: ['kyc'] }],
    changed: { approversAdded: ['Lead Three'], approversChanged: ['Lead One'], approversRevoked: ['Lead Two'], maxTier: 'RO',
      notes: ['A note.'], warnings: ['Team Two has no lead in QueryHub. Only admins approve requests to kyc.'], overridesRemoved: ['x'] },
  };
  const s = W.qhOwnerChangeSay(r, 'orders-main');
  assert.equal(s.text, 'Lead Three (only kyc) can approve RO requests to orders-main now.'
    + ' The databases that Lead One (all databases except kyc) can approve changed.'
    + ' Lead Two cannot approve requests to orders-main now.'
    + ' QueryHub removed the override on x. The connection owner owns it now.'
    + ' A note.');
  assert.deepEqual(s.warnings, ['Team Two has no lead in QueryHub. Only admins approve requests to kyc.']);
  assert.deepEqual(W.qhOwnerChangeSay({ changed: {} }, 'orders-main'), { text: 'The approvers did not change.', warnings: [] });
});

// ---------- 2: role scope text ----------

test('role scope: a database-scoped row never reads as the whole connection', () => {
  assert.equal(W.qhRoleTargetText('main-db', { scopeDatabase: 'kyc' }), 'main-db / kyc');
  assert.equal(W.qhRoleTargetText('main-db', { exceptDatabases: ['kyc', 'x'] }), 'main-db, except kyc, x');
  assert.equal(W.qhRoleTargetText('main-db', { scopeDatabase: null, exceptDatabases: [] }), 'main-db');
  assert.equal(W.qhRoleTargetText('main-db', {}), 'main-db');
});

// ---------- 3: client calls ----------

function client() {
  const win = bareWindow();
  const calls = [];
  win.dispatchEvent = () => true;
  win.Event = class { constructor(type) { this.type = type; } };
  win.fetch = async (url, o) => {
    calls.push({ url: String(url), method: (o && o.method) || 'GET', body: o && o.body ? JSON.parse(o.body) : null });
    return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' };
  };
  return { api: loadInto(win, 'qh-api.jsx').qhApi, calls };
}

test('client: the owner calls use PUT and DELETE with encoded path parts', async () => {
  const { api, calls } = client();
  await api.adminSetConnectionOwner('c 1', '7');
  await api.adminSetConnectionOwner('c 1', null);
  await api.adminSetDatabaseOwner('c 1', 'a/b', '12');
  await api.adminRemoveDatabaseOwner('c 1', 'a/b');
  assert.ok(calls[0].url.endsWith('/admin/connections/c%201/owner'));
  assert.equal(calls[0].method, 'PUT');
  assert.deepEqual(calls[0].body, { teamId: 7 }, 'a string of digits goes out as a number');
  assert.deepEqual(calls[1].body, { teamId: null });
  assert.ok(calls[2].url.endsWith('/admin/connections/c%201/databases/a%2Fb/owner'));
  assert.equal(calls[2].method, 'PUT');
  assert.deepEqual(calls[2].body, { teamId: 12 });
  assert.ok(calls[3].url.endsWith('/admin/connections/c%201/databases/a%2Fb/owner'));
  assert.equal(calls[3].method, 'DELETE');
});

// ---------- 4: the mock ----------

function mockApi() {
  const win = bareWindow();
  // No timer may run while the files load. After that, the fake latency runs
  // at once, so each call settles in this test.
  win.setTimeout = () => 0;
  win.clearTimeout = () => {};
  win.setInterval = () => 0;
  win.clearInterval = () => {};
  loadInto(win, 'qh-data.jsx');
  const src = readFileSync(resolve(HERE, '..', '..', 'qh-api-mock.jsx'), 'utf8');
  const code = transformSync(src, { loader: 'jsx', jsx: 'transform', jsxFactory: 'React.createElement', jsxFragment: 'React.Fragment' }).code;
  new Function('window', 'with (window) {\n' + code + '\n}')(win);
  win.setTimeout = (fn) => setTimeout(fn, 0);
  return win.qhApi;
}

test('mock: every new owner call exists', () => {
  const api = mockApi();
  for (const n of ['adminConnectionOwners', 'adminSetConnectionOwner', 'adminSetDatabaseOwner', 'adminRemoveDatabaseOwner']) {
    assert.equal(typeof api[n], 'function', n);
  }
});

test('mock: the seeded branches', async () => {
  const api = mockApi();
  const main = await api.adminConnectionOwners('prod-main');
  assert.equal(main.owners.length, 1, 'one owner set by hand');
  assert.equal(main.owners[0].syncedFrom, null);
  assert.deepEqual(main.databaseOwners.map(o => o.database), ['analytics', 'users'], 'two overrides, sorted');
  assert.ok(main.databaseOwners.every(o => o.inCatalog === true));
  assert.ok(main.databaseOwners.some(o => o.team.leads.length === 0), 'one override team has no lead');
  assert.ok(main.databases.indexOf('payments') >= 0);
  assert.ok(main.teams.length > 0 && main.teams.every(t => Array.isArray(t.leads)));
  for (const a of main.approvers) {
    if (a.database) assert.deepEqual(a.exceptDatabases, []);
    else assert.deepEqual(a.exceptDatabases, ['analytics', 'users']);
  }
  const orders = await api.adminConnectionOwners('svc-prod-orders');
  assert.equal(orders.owners[0].syncedFrom, 'pod-sync', 'a synced owner');
  assert.equal(orders.databaseOwners[0].inCatalog, false, 'an override that the catalog does not list');
  assert.equal(orders.databaseOwners[0].syncedFrom, 'pod-sync');
  const billing = await api.adminConnectionOwners('svc-prod-billing');
  assert.equal(billing.owners.length, 2, 'a legacy connection with two owner teams');
  const staging = await api.adminConnectionOwners('staging');
  assert.equal(staging.owners.length, 0, 'a connection with no owner');
});

test('mock: an override to the connection owner team is refused, one to a team with no lead warns', async () => {
  const api = mockApi();
  const main = await api.adminConnectionOwners('prod-main');
  const ownerId = main.owners[0].id;
  await assert.rejects(api.adminSetDatabaseOwner('prod-main', 'payments', ownerId), e => e.status === 409);
  const noLead = main.teams.find(t => t.leads.length === 0 && t.id !== ownerId);
  const r = await api.adminSetDatabaseOwner('prod-main', 'payments', noLead.id);
  assert.ok(r.databaseOwners.some(o => o.database === 'payments'));
  assert.match(r.changed.warnings[0], /has no lead in QueryHub\. Only admins approve requests to payments\./);
  assert.deepEqual(r.changed.overridesRemoved, []);
});

test('mock: a new connection owner removes only its own override', async () => {
  const api = mockApi();
  const main = await api.adminConnectionOwners('prod-main');
  const ovr = main.databaseOwners.find(o => o.team.leads.length > 0);
  const r = await api.adminSetConnectionOwner('prod-main', ovr.team.id);
  assert.deepEqual(r.owners.map(o => o.id), [ovr.team.id]);
  assert.deepEqual(r.changed.overridesRemoved, [ovr.database]);
  assert.equal(r.databaseOwners.length, 1, 'the other override stays');
  const none = await api.adminSetConnectionOwner('prod-main', null);
  assert.deepEqual(none.owners, []);
  assert.equal(none.databaseOwners.length, 1, 'removing the owner keeps the overrides');
});

test('mock: a synced owner and a synced override refuse a change', async () => {
  const api = mockApi();
  await assert.rejects(api.adminSetConnectionOwner('svc-prod-orders', null), e => e.status === 409);
  await assert.rejects(api.adminRemoveDatabaseOwner('svc-prod-orders', 'orders_archive'), e => e.status === 409);
  await assert.rejects(api.adminRemoveDatabaseOwner('prod-main', 'payments'), e => e.status === 404);
});

test('mock: picking one owner replaces the two legacy owners', async () => {
  const api = mockApi();
  const billing = await api.adminConnectionOwners('svc-prod-billing');
  const r = await api.adminSetConnectionOwner('svc-prod-billing', billing.owners[0].id);
  assert.equal(r.owners.length, 1);
});

test('mock: removing an override puts the database back on the connection owner', async () => {
  const api = mockApi();
  const r = await api.adminRemoveDatabaseOwner('prod-main', 'analytics');
  assert.deepEqual(r.databaseOwners.map(o => o.database), ['users']);
});

// ---------- 5: the dialog ----------

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx',
  'qh-admin-data.jsx', 'qh-admin-effective.jsx', 'qh-admin-access.jsx', 'qh-admin-mask.jsx'];

const STATE = () => ({
  owners: [{ id: '1', name: 'team-one', displayName: 'Team One', syncedFrom: null, leads: ['Lead One'] }],
  databaseOwners: [
    { database: 'kyc', team: T2, syncedFrom: null, inCatalog: true },
    { database: 'old_db', team: T3, syncedFrom: 'pod-sync', inCatalog: false },
  ],
  databases: ['kyc', 'main'],
  approvers: [{ name: 'Lead One', maxTier: 'RO', database: null, exceptDatabases: ['kyc', 'old_db'] },
    { name: 'Lead Three', maxTier: 'RO', database: 'old_db', exceptDatabases: [] }],
  maxTier: 'RO',
  teams: [T1, T2, T3],
});

async function mountDialog() {
  const calls = [];
  const answer = (extra) => Promise.resolve({ ...STATE(), changed: { approversAdded: [], approversRevoked: [], approversChanged: [], maxTier: 'RO', notes: [], warnings: [], overridesRemoved: [], ...extra } });
  const p = page(FILES, { url: 'https://localhost/#admin/conns', prep: (win) => {
    win.confirm = () => { throw new Error('window.confirm must not be used'); };
    win.qhApi = {
      adminConnectionOwners: () => Promise.resolve(STATE()),
      adminSetConnectionOwner: (c, t) => { calls.push(['owner', c, t]); return answer({}); },
      adminSetDatabaseOwner: (c, d, t) => { calls.push(['db', c, d, t]); return answer({ warnings: ['Team Three warns here.'] }); },
      adminRemoveDatabaseOwner: (c, d) => { calls.push(['rm', c, d]); return answer({}); },
    };
  } });
  await p.render(p.React.createElement(p.win.ConnOwnersForm, { st: {}, conn: { id: 'c1', name: 'orders-main' }, onDone: () => {} }));
  await p.flush();
  return { p, calls };
}
const row = (p, db) => p.doc.querySelector('.qh-owndb-row[data-db="' + db + '"]');
const options = (p) => p.all('.qh-mxcombo-list [role=option]').map(o => o.querySelector('.qh-mxcombo-l').textContent);
const pickOption = (p, label) => {
  const o = p.all('.qh-mxcombo-list [role=option]').find(x => x.querySelector('.qh-mxcombo-l').textContent === label);
  assert.ok(o, 'no option "' + label + '"');
  return p.React.act(() => o.dispatchEvent(new p.win.MouseEvent('mousedown', { bubbles: true })));
};

test('dialog: one row per database, the inherited owner muted in the picker, the override plain', jsdomOpts, async () => {
  const { p } = await mountDialog();
  assert.deepEqual(p.all('.qh-owndb-row').map(r => r.getAttribute('data-db')), ['kyc', 'main', 'old_db']);
  assert.equal(row(p, 'main').querySelector('input').value, 'From connection: Team One');
  assert.ok(row(p, 'main').querySelector('.qh-owndb-pick.is-inherited'), 'an inherited owner reads muted');
  assert.equal(row(p, 'kyc').querySelector('input').value, 'Team Two (no lead)');
  assert.equal(row(p, 'kyc').querySelector('.qh-owndb-pick.is-inherited'), null);
  assert.ok([...row(p, 'kyc').querySelectorAll('button')].some(b => b.textContent === 'Use the connection owner'));
  assert.ok([...row(p, 'main').querySelectorAll('button')].every(b => b.textContent !== 'Use the connection owner'));
  assert.match(row(p, 'old_db').textContent, /not in the catalog/);
  assert.match(row(p, 'old_db').textContent, /synced from pod-sync/);
  assert.equal(row(p, 'old_db').querySelector('input'), null, 'a synced override is read-only');
  const lines = p.all('.qh-owner-row').map(r => r.textContent);
  assert.ok(lines.some(t => /Lead One.*all databases except kyc, old_db/.test(t)));
  assert.ok(lines.some(t => /Lead Three.*only old_db/.test(t)));
});

test('dialog: the database picker starts with the connection owner and never lists its team', jsdomOpts, async () => {
  const { p, calls } = await mountDialog();
  await p.click(row(p, 'main').querySelector('input'));
  const opts = options(p);
  assert.equal(opts[0], 'From connection: Team One');
  assert.ok(opts.every(o => !o.startsWith('Team One')), 'the connection owner team is not offered');
  assert.ok(opts.indexOf('Team Three (Lead Three)') >= 0);
  await pickOption(p, 'Team Three (Lead Three)');
  await p.flush();
  assert.deepEqual(calls, [['db', 'c1', 'main', '3']], 'a pick saves at once');
  assert.equal(row(p, 'main').querySelector('.qh-owndb-said').textContent, 'Saved');
  assert.ok(p.all('[role=alert]').some(el => el.textContent === 'Team Three warns here.'), 'the warning shows');
});

test('dialog: Use the connection owner removes the override', jsdomOpts, async () => {
  const { p, calls } = await mountDialog();
  const b = [...row(p, 'kyc').querySelectorAll('button')].find(x => x.textContent === 'Use the connection owner');
  await p.click(b);
  await p.flush();
  assert.deepEqual(calls, [['rm', 'c1', 'kyc']]);
});

test('dialog: No owner asks first, Keep owner calls nothing, Remove owner saves null', jsdomOpts, async () => {
  const { p, calls } = await mountDialog();
  const pick = p.doc.querySelector('.qh-own-pick input');
  assert.ok(pick, 'the owner picker shows');
  await p.click(pick);
  assert.equal(options(p)[0], 'No owner');
  await pickOption(p, 'No owner');
  const ask = () => p.all('.qh-revokeconfirm');
  assert.equal(ask().length, 1);
  assert.match(ask()[0].textContent, /Remove Team One as the owner of orders-main\?/);
  assert.deepEqual(calls, [], 'the pick alone calls nothing');
  await p.click([...ask()[0].querySelectorAll('button')].find(x => x.textContent === 'Keep owner'));
  assert.equal(ask().length, 0);
  await p.click(pick);
  await pickOption(p, 'No owner');
  await p.click([...ask()[0].querySelectorAll('button')].find(x => x.textContent === 'Remove owner'));
  await p.flush();
  assert.deepEqual(calls, [['owner', 'c1', null]]);
});

test('dialog: another team as the owner saves at once', jsdomOpts, async () => {
  const { p, calls } = await mountDialog();
  await p.click(p.doc.querySelector('.qh-own-pick input'));
  await pickOption(p, 'Team Three (Lead Three)');
  await p.flush();
  assert.deepEqual(calls, [['owner', 'c1', '3']]);
});
