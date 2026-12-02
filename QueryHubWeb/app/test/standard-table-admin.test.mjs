// The standard table on the small admin lists (2026-12-02): the pause history,
// the People sync lists, and the Metrics lists. Each column list is checked
// with qhTableApply: one filter keeps the right rows and one sort gives the
// right order. The mounted screens are covered by their own test files.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const w = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-data.jsx', 'qh-admin-effective.jsx', 'qh-admin-access.jsx',
  'qh-admin.jsx', 'qh-admin-insights.jsx', 'qh-admin-peoplesync.jsx', 'qh-table.jsx');

const pick = (rows, cols, filters, sort) =>
  w.qhTableApply(rows, cols, { filters: filters || {}, sort: sort || null }).map(r => r.id);

// ---------- kill switch history ----------

const PAUSES = [
  { id: 1, startedAt: '2026-11-01T10:00:00Z', endedAt: '2026-11-01T10:30:00Z', by: 'Dana Example', message: 'Incident one', cancelledCount: 3 },
  { id: 2, startedAt: '2026-11-05T10:00:00Z', endedAt: '2026-11-05T10:05:00Z', by: 'Eli Example', message: 'Disk full', cancelledCount: 0 },
  { id: 3, startedAt: '2026-11-03T10:00:00Z', endedAt: null, by: 'Dana Example', message: '', cancelledCount: null },
];

test('kill history: the By filter keeps rows and Lasted sorts by length', () => {
  const cols = w.qhKillCols([]);
  assert.deepEqual(cols.map(c => c.key), ['when', 'by', 'why', 'lasted', 'cancelled']);
  assert.deepEqual(pick(PAUSES, cols, { by: { text: 'eli' } }), [2]);
  assert.deepEqual(pick(PAUSES, cols, { why: { text: 'incident' } }), [1]);
  assert.deepEqual(pick(PAUSES, cols, null, { key: 'lasted', dir: 'desc' }), [1, 2, 3], 'a pause still on sorts last');
  assert.deepEqual(pick(PAUSES, cols, null, { key: 'when', dir: 'desc' }), [2, 3, 1]);
  assert.deepEqual(pick(PAUSES, cols, null, { key: 'cancelled', dir: 'desc' }), [1, 2, 3]);
});

// ---------- People sync ----------

const UNRES = [
  { id: 1, pod: 'Pod B', name: 'Ada Example', email: 'ada@example.test', why: 'No account' },
  { id: 2, pod: 'Pod A', name: 'Bo Example', email: '', why: 'Two accounts' },
  { id: 3, pod: 'Pod B', name: 'Cy Example', email: 'cy@example.test', why: 'No account' },
];
test('people sync: unresolved people filter by pod pick and sort by name', () => {
  const cols = w.qhPsyncUnresCols();
  assert.deepEqual(pick(UNRES, cols, { pod: { picked: ['Pod B'] } }), [1, 3]);
  assert.deepEqual(pick(UNRES, cols, { email: { text: 'cy@' } }), [3]);
  assert.deepEqual(pick(UNRES, cols, null, { key: 'name', dir: 'desc' }), [3, 2, 1]);
});

const HOLD = [
  { id: 1, person: 'Ada Example', team: 'pod-a', moveTo: ['pod-b'] },
  { id: 2, person: 'Bo Example', team: 'pod-c', moveTo: [] },
  { id: 3, person: 'Cy Example', team: 'pod-a', moveTo: ['pod-b', 'pod-d'] },
];
test('people sync: hold list filters on every Now in value and sorts by team', () => {
  const cols = w.qhPsyncHoldCols();
  assert.deepEqual(pick(HOLD, cols, { moveTo: { picked: ['pod-d'] } }), [3]);
  assert.deepEqual(pick(HOLD, cols, { team: { picked: ['pod-a'] } }), [1, 3]);
  assert.deepEqual(pick(HOLD, cols, null, { key: 'team', dir: 'desc' }), [2, 1, 3]);
});

const HIST = [
  { id: 1, at: '2026-12-01T05:00:00Z', action: 'people_sync_run', actor: 'people_sync', details: {} },
  { id: 2, at: '2026-12-01T09:00:00Z', action: 'people_sync_enabled_set', actor: 'Dana Example', details: { to: 'off' } },
  { id: 3, at: '2026-11-30T05:00:00Z', action: 'people_sync_skipped', actor: 'people_sync', details: {} },
];
test('people sync: history filters by who and by the event sentence, sorts by time', () => {
  const cols = w.qhPsyncHistCols();
  assert.deepEqual(pick(HIST, cols, { by: { picked: ['Daily job'] } }), [1, 3]);
  assert.deepEqual(pick(HIST, cols, { event: { text: 'paused' } }), [2, 3]);
  assert.deepEqual(pick(HIST, cols, null, { key: 'when', dir: 'desc' }), [2, 1, 3]);
  assert.deepEqual(pick(HIST, cols, null, { key: 'when', dir: 'asc' }), [3, 1, 2]);
});

// ---------- Metrics ----------

const LOW = [
  { id: 1, user: 'Ada Example', rating: 2, feedback: 'Too slow', when: '2026-11-10T10:00:00Z' },
  { id: 2, user: 'Bo Example', rating: 1, feedback: 'Wrong result', when: '2026-11-12T10:00:00Z' },
  { id: 3, user: 'Cy Example', rating: 2, feedback: '', when: null },
];
test('metrics: low ratings filter by rating pick and sort by rating as a number', () => {
  const cols = w.qhInsLowCols();
  assert.deepEqual(pick(LOW, cols, { rating: { picked: ['2★'] } }), [1, 3]);
  assert.deepEqual(pick(LOW, cols, { feedback: { text: 'wrong' } }), [2]);
  assert.deepEqual(pick(LOW, cols, null, { key: 'rating', dir: 'asc' }), [2, 1, 3]);
  assert.deepEqual(pick(LOW, cols, null, { key: 'when', dir: 'desc' }), [2, 1, 3], 'an empty time sorts last');
});

const IMPORTS = [
  { id: 1, when: '2026-11-10T10:00:00Z', user: 'Ada Example', target: 'db-a', db: 'main', table: 'items', isNew: false, status: 'completed', rows: 9, bytes: 900 },
  { id: 2, when: '2026-11-11T10:00:00Z', user: 'Bo Example', target: 'db-b', db: 'main', table: 'people', isNew: true, status: 'failed', rows: 10, bytes: 50 },
  { id: 3, when: '2026-11-12T10:00:00Z', user: 'Ada Example', target: 'db-a', db: 'other', table: 'logs', isNew: false, status: 'completed', rows: 100, bytes: 5000 },
];
test('metrics: CSV imports filter by status and sort rows and size as numbers', () => {
  const cols = w.qhInsImportCols();
  assert.deepEqual(pick(IMPORTS, cols, { status: { picked: ['failed'] } }), [2]);
  assert.deepEqual(pick(IMPORTS, cols, { target: { text: 'db-a / other' } }), [3]);
  assert.deepEqual(pick(IMPORTS, cols, { table: { text: '(new)' } }), [2]);
  assert.deepEqual(pick(IMPORTS, cols, null, { key: 'rows', dir: 'asc' }), [1, 2, 3], '10 comes after 9');
  assert.deepEqual(pick(IMPORTS, cols, null, { key: 'bytes', dir: 'asc' }), [2, 1, 3]);
});

test('metrics: the who table builds its columns from the keys and sorts numbers as numbers', () => {
  const rows = [
    { id: 1, team: 'alpha', grants: 10 },
    { id: 2, team: 'beta', grants: 9 },
    { id: 3, team: 'gamma', grants: null },
  ];
  const cols = w.qhInsWhoCols(rows);
  assert.deepEqual(cols.map(c => c.key + ':' + c.filter + '/' + c.sort), ['id:text/number', 'team:text/text', 'grants:text/number']);
  assert.deepEqual(pick(rows, cols, null, { key: 'grants', dir: 'asc' }), [2, 1, 3], '9 before 10, empty last');
  assert.deepEqual(pick(rows, cols, { team: { text: 'et' } }), [2]);
  const mixed = w.qhInsWhoCols([{ id: 1, v: 'x' }, { id: 2, v: 5 }]);
  assert.equal(mixed.find(c => c.key === 'v').sort, 'text', 'a mixed column sorts as text');
  assert.deepEqual(w.qhInsWhoCols([]), []);
});

// ---------- source contract ----------

test('each converted table calls useQhTable and renders QhTableHead (source contract)', () => {
  const checks = [
    ['qh-admin.jsx', 'QhKillTable', /function QhKillTable[\s\S]*?useQhTable\(qhKillCols\([\s\S]*?<QhTableHead /],
    ['qh-admin-peoplesync.jsx', 'QhPsyncUnresTable', /function QhPsyncUnresTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
    ['qh-admin-peoplesync.jsx', 'QhPsyncHoldTable', /function QhPsyncHoldTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
    ['qh-admin-peoplesync.jsx', 'QhPsyncHistTable', /function QhPsyncHistTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
    ['qh-admin-insights.jsx', 'QhInsLowTable', /function QhInsLowTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
    ['qh-admin-insights.jsx', 'QhInsImportsTable', /function QhInsImportsTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
    ['qh-admin-insights.jsx', 'QhInsWhoTable', /function QhInsWhoTable[\s\S]*?useQhTable\([\s\S]*?<QhTableHead /],
  ];
  for (const [file, name, re] of checks) assert.match(web(file), re, name + ' in ' + file);
  assert.match(web('qh-admin.jsx'), /<QhKillTable rows=\{rows\}/);
  assert.match(web('qh-admin-insights.jsx'), /<QhInsImportsTable rows=\{imports\}/);
});
