// The standard table on the five access lists (the standard table, 2026-12-02):
// Grants (Overview and By grant), Auto-approve, Admin scopes and People.
// Each list has a column builder. The tests run the real builders through
// `qhTableApply` on mock rows: one filter keeps the right rows, one sort gives
// the right order. A source contract checks that each screen uses the table.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const w = loadInto(bareWindow(), 'qh-data.jsx', 'qh-modal.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx', 'qh-admin-access.jsx');
const ids = (rows) => rows.map(r => r.id);
const run = (rows, cols, filters, sort) => ids(w.qhTableApply(rows, cols, { filters: filters || {}, sort: sort || null }));

// ---------- Grants, By grant ----------

const GRANTS = [
  { id: 1, subjectType: 'user', subject: 'U0EXAMPLE001', subjectName: 'Ada Example', connectionId: 'conn-a', databases: ['*'], tier: 'RW', expiresAt: '2026-12-20T00:00:00Z', grantedBy: 'U0EXAMPLE009', grantedByName: 'Cem Example' },
  { id: 2, subjectType: 'user', subject: 'U0EXAMPLE002', subjectName: 'Ben Example', connectionId: 'conn-b', databases: ['*'], tier: 'RO', expiresAt: null, grantedBy: 'U0EXAMPLE009', grantedByName: 'Cem Example' },
  { id: 3, subjectType: 'team', subject: 'payments', subjectName: 'payments', connectionId: 'conn-a', databases: ['*'], tier: 'RO', expiresAt: '2026-12-05T00:00:00Z', grantedBy: 'U0EXAMPLE008', grantedByName: 'Dara Example' },
  { id: 4, subjectType: 'user', subject: 'U0EXAMPLE003', subjectName: 'Eli Example', connectionId: 'conn-c', databases: ['*'], tier: 'DDL', expiresAt: '2026-12-10T00:00:00Z', grantedBy: 'U0EXAMPLE008', grantedByName: 'Dara Example' },
];

test('grants: the subject filter reads the name and the handle', () => {
  const cols = w.qhAccGrantCols([]);
  assert.deepEqual(run(GRANTS, cols, { subject: { text: 'ben' } }), [2]);
  assert.deepEqual(run(GRANTS, cols, { subject: { text: 'U0EXAMPLE003' } }), [4]);
  assert.deepEqual(run(GRANTS, cols, { tier: { picked: ['RO'] } }), [2, 3]);
  assert.deepEqual(run(GRANTS, cols, { by: { text: 'dara' } }), [3, 4]);
});

test('grants: ends sort as dates and a grant with no end goes last', () => {
  const cols = w.qhAccGrantCols([]);
  assert.deepEqual(run(GRANTS, cols, null, { key: 'ends', dir: 'asc' }), [3, 4, 1, 2]);
  assert.deepEqual(run(GRANTS, cols, null, { key: 'ends', dir: 'desc' }), [1, 4, 3, 2]);
  assert.deepEqual(run(GRANTS, cols, null, { key: 'subject', dir: 'asc' }), [1, 2, 4, 3]);
  assert.deepEqual(run(GRANTS, cols, null, { key: 'actions', dir: 'asc' }), [1, 2, 3, 4], 'the actions column does not sort');
});

// ---------- Overview list (grid) ----------

const sum = (over) => ({ eff: new Set(), tiers: {}, from: '', flags: [], nearest: null, ...over });
const SUBJECTS = [
  { id: 1, s: { name: 'Ada Example', handle: 'U0EXAMPLE001' }, sum: sum({ eff: new Set(['a', 'b', 'c']), tiers: { RW: 3 }, from: 'direct', flags: [{ text: 'RW on PROD' }, { text: 'No end date' }], nearest: Date.parse('2026-12-09T00:00:00Z') }) },
  { id: 2, s: { name: 'Ben Example', handle: 'U0EXAMPLE002' }, sum: sum({ eff: new Set(['a']), tiers: { RO: 1 }, from: 'via payments' }) },
  { id: 3, s: { name: 'Cem Example', handle: 'U0EXAMPLE003' }, sum: sum({ eff: new Set(['a', 'b']), tiers: { RO: 2 }, from: 'direct', flags: [{ text: 'No end date' }], nearest: Date.parse('2026-12-04T00:00:00Z') }) },
];

test('overview: the Flags filter reads every flag and Reach sorts by server count', () => {
  const cols = w.qhAccListCols('people');
  assert.equal(cols[0].label, 'Person');
  assert.equal(w.qhAccListCols('teams')[0].label, 'Team');
  assert.deepEqual(run(SUBJECTS, cols, { flags: { picked: ['No end date'] } }), [1, 3]);
  assert.deepEqual(run(SUBJECTS, cols, { reach: { text: 'payments' } }), [2]);
  assert.deepEqual(run(SUBJECTS, cols, { who: { text: 'U0EXAMPLE003' } }), [3]);
  assert.deepEqual(run(SUBJECTS, cols, null, { key: 'reach', dir: 'desc' }), [1, 3, 2]);
  assert.deepEqual(run(SUBJECTS, cols, null, { key: 'ends', dir: 'asc' }), [3, 1, 2], 'no live end sorts last');
});

// ---------- Auto-approve ----------

const AUTO = [
  { id: 1, user: 'U0EXAMPLE001', userName: 'Ada Example', connectionId: 'conn-a', databaseId: 'db1', tier: 'RO', expiresAt: '2026-12-08T00:00:00Z', runCount: 5, createdBy: 'U0EXAMPLE009', createdByName: 'Cem Example' },
  { id: 2, user: 'U0EXAMPLE002', userName: 'Ben Example', connectionId: 'conn-b', databaseId: null, tier: 'RW', expiresAt: null, runCount: 0, createdBy: 'U0EXAMPLE008', createdByName: 'Dara Example' },
  { id: 3, user: 'U0EXAMPLE003', userName: 'Eli Example', connectionId: null, databaseId: null, tier: 'RO', expiresAt: '2026-12-03T00:00:00Z', createdBy: 'U0EXAMPLE009', createdByName: 'Cem Example' },
];

test('auto-approve: scope and tier filters, runs sort with an unknown count last', () => {
  const cols = w.qhAccAutoCols();
  assert.deepEqual(run(AUTO, cols, { scope: { text: 'conn-b' } }), [2]);
  assert.deepEqual(run(AUTO, cols, { scope: { text: 'every server' } }), [3], 'a fleet-wide rule has its own scope text');
  assert.deepEqual(run(AUTO, cols, { tier: { picked: ['RO'] } }), [1, 3]);
  assert.deepEqual(run(AUTO, cols, null, { key: 'runs', dir: 'desc' }), [1, 2, 3]);
  assert.deepEqual(run(AUTO, cols, null, { key: 'ends', dir: 'asc' }), [3, 1, 2]);
});

// ---------- Admin scopes ----------

const SCOPES = [
  { id: 1, admin: 'Ada Example', role: 'super', canApprove: ['RO', 'RW', 'DDL'], connections: ['*'], expiresAt: null },
  { id: 2, admin: 'Ben Example', role: 'dba', canApprove: ['RO'], connections: ['conn-a', 'conn-b'], expiresAt: '2026-12-15T00:00:00Z' },
  { id: 3, admin: 'Cem Example', role: 'dba', canApprove: ['RO', 'RW'], connections: ['conn-c'], expiresAt: '2026-12-06T00:00:00Z' },
];

test('scopes: role and tier values, connection text, ends sort', () => {
  const cols = w.qhAccScopeCols();
  assert.deepEqual(run(SCOPES, cols, { role: { picked: ['DBA'] } }), [2, 3]);
  assert.deepEqual(run(SCOPES, cols, { approve: { picked: ['RW'] } }), [1, 3], 'a cell with several tiers matches each of them');
  assert.deepEqual(run(SCOPES, cols, { conns: { text: 'conn-b' } }), [2]);
  assert.deepEqual(run(SCOPES, cols, null, { key: 'ends', dir: 'asc' }), [3, 2, 1]);
  assert.deepEqual(run(SCOPES, cols, null, { key: 'admin', dir: 'desc' }), [3, 2, 1]);
});

// ---------- People ----------

const PEOPLE = [
  { id: 1, handle: 'U0EXAMPLE001', name: 'Ada Example', enabled: true },
  { id: 2, handle: 'U0EXAMPLE002', name: 'Ben Example', enabled: false },
  { id: 3, handle: 'U0EXAMPLE003', name: 'Cem Example', enabled: true },
  { id: 4, handle: 'U0EXAMPLE004', name: 'Dara Example' },
];
const TEAMS = [
  { id: 't1', name: 'payments', members: ['U0EXAMPLE001', 'U0EXAMPLE003'] },
  { id: 't2', name: 'data', members: ['U0EXAMPLE001'] },
];
const teamsOf = (h) => TEAMS.filter(t => t.members.includes(h));

test('people: the Teams filter reads every team and Status has two values', () => {
  const cols = w.qhAccPeopleCols(teamsOf, [], 'loading');
  assert.deepEqual(run(PEOPLE, cols, { teams: { picked: ['data'] } }), [1]);
  assert.deepEqual(run(PEOPLE, cols, { teams: { picked: ['payments'] } }), [1, 3]);
  assert.deepEqual(run(PEOPLE, cols, { status: { picked: ['Disabled'] } }), [2]);
  assert.deepEqual(run(PEOPLE, cols, { handle: { text: 'example004' } }), [4]);
  assert.deepEqual(run(PEOPLE, cols, null, { key: 'person', dir: 'desc' }), [4, 3, 2, 1]);
  assert.deepEqual(run(PEOPLE, cols, null, { key: 'teams', dir: 'asc' }), [3, 1, 2, 4], 'no team sorts last');
  const opts = w.qhTableOptions(PEOPLE, cols, { filters: {} }, 'teams');
  assert.deepEqual(opts.map(o => o.value + ':' + o.n), ['data:1', 'payments:2']);
});

// ---------- source contract ----------

test('each of the five components calls useQhTable and renders QhTableHead', () => {
  const src = web('qh-admin-access.jsx');
  const body = (name) => {
    const at = src.indexOf('function ' + name + '(');
    assert.ok(at >= 0, name + ' exists');
    const next = src.indexOf('\nfunction ', at + 10);
    return src.slice(at, next < 0 ? src.length : next);
  };
  for (const name of ['GraList', 'GrantsView', 'AutoView', 'ScopesView', 'TeamsView']) {
    const b = body(name);
    assert.match(b, /useQhTable\(/, name + ' calls useQhTable');
    assert.match(b, /<QhTableHead /, name + ' renders QhTableHead');
    assert.match(b, /<QhTableNote /, name + ' renders QhTableNote');
    assert.match(b, /<QhTableNoMatch /, name + ' renders QhTableNoMatch');
  }
  assert.match(body('GraList'), /grid headClass="qh-gra-head" filterClass="qh-gra-colfilter"/);
});
