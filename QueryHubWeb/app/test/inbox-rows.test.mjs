// Requests and approvals (2026-12-07): one row model for four kinds of pending
// work, in the standard table.
//
//   * Each kind maps to the same row: kind, who, connection / DB, tier, the
//     time it started to wait, status, reason.
//   * Only a submitted access request is a row. The other lists are pending only.
//   * The badge counts every row. The Kind chips count each kind.
//   * The default sort puts the longest wait first. Kind, Who, Connection / DB,
//     Tier and Status filter through the standard table.
//   * After a decision the next row opens, else the one before.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-table.jsx');

const ago = (min) => new Date(Date.now() - min * 60000).toISOString();

const ST = {
  queue: [
    { id: 'q1', submitter: { name: 'dev.one', slackId: 'U0EXAMPLE001' }, connectionId: 'orders-main', databaseId: 'orders',
      tier: 'RW', sql: "UPDATE orders\nSET status = 'held'\nWHERE id = 4;", justification: 'Ticket 4411.', submittedAt: ago(4) },
    { id: 'q2', submitter: { name: 'Sam Example', slackId: 'U0EXAMPLE002' }, connectionId: 'pay-main', databaseId: 'pay',
      tier: 'DDL', escalate: true, sql: 'ALTER TABLE payouts ADD COLUMN b int;', reason: 'New column.', submittedAt: ago(12),
      bundleId: 'B1', bundlePosition: 2, bundleSize: 5 },
  ],
  manualRuns: [
    { id: 'm1', requester: { slackId: 'U0EXAMPLE003', name: null }, connectionId: 'pay-main', databaseId: 'pay', tier: 'DDL',
      sql: 'ALTER TABLE t OWNER TO app;', reason: 'Owner change.', createdAt: ago(1500), escalatedAt: ago(1440) },
  ],
  endpointReqs: [
    { id: 'er_1', server: null, database: null, tier: 'RO', requester: 'dev.two', requestedAt: ago(60), status: 'submitted',
      reason: '[server: pay-prod] [requested tier: RO] Need read access for the weekly report.',
      match: { typed: 'pay-prod', saved: null, exact: null, candidates: [] }, askedAt: ago(30) },
    { id: 'er_2', server: 'pay-main', database: 'pay', tier: 'RO', requester: 'dev.two', requestedAt: ago(90), status: 'approved', reason: 'Old.' },
  ],
  autoRequests: [
    { id: 'ar_1', requester: 'dev.three', requesterName: 'Ece Example', connectionId: 'crm-main', databaseId: 'crm', tier: 'RO',
      days: null, windowMinutes: 480, windowLabel: '8h', reason: 'Same lookup all afternoon.', requestedAt: ago(120) },
  ],
};

test('four kinds map to one row shape', () => {
  const rows = pure.qhInboxRows(ST);
  assert.deepEqual(rows.map(r => r.key), ['query:q1', 'query:q2', 'manual:m1', 'access:er_1', 'window:ar_1']);
  const [q1, q2, m1, a1, w1] = rows;
  assert.equal(q1.kindLabel, 'Query');
  assert.equal(q1.who, 'Dev One', 'a handle reads as a name');
  assert.equal(q1.whoHandle, 'dev.one');
  assert.equal(q1.target, 'orders-main / orders');
  assert.equal(q1.reason, 'Ticket 4411.');
  assert.equal(q1.summary, "UPDATE orders SET status = 'held' WHERE id = 4;");
  assert.equal(q1.ddl, false);
  assert.equal(q1.status, 'Waiting for a decision');
  assert.equal(q2.ddl, true);
  assert.equal(q2.bundle, '2 of 5');
  assert.equal(q2.reason, 'New column.', 'the legacy reason field still reads');
  assert.equal(m1.kindLabel, 'Run manually');
  assert.equal(m1.who, 'U0EXAMPLE003', 'no name: the id stays');
  assert.equal(m1.at, ST.manualRuns[0].escalatedAt);
  assert.equal(m1.status, 'Waiting for a DBA to run it');
  assert.equal(a1.kindLabel, 'Access');
  assert.equal(a1.target, 'pay-prod / all databases', 'the typed name, and all databases for no database');
  assert.equal(a1.reason, 'Need read access for the weekly report.', 'the prefixes are gone');
  assert.equal(a1.status, 'Asked the requester');
  assert.equal(w1.kindLabel, 'Auto-approve');
  assert.equal(w1.who, 'Ece Example');
  assert.equal(w1.tierLabel, 'RO · 8h');
});

test('a missing list or field gives no row and no crash', () => {
  assert.deepEqual(pure.qhInboxRows(null), []);
  assert.deepEqual(pure.qhInboxRows({}), []);
  const [r] = pure.qhInboxRows({ queue: [{ id: 'x', tier: 'RO' }] });
  assert.equal(r.who, '');
  assert.equal(r.target, '? / all databases');
  assert.equal(r.at, null);
  assert.equal(pure.qhInboxWindowLabel({ days: 1 }), '1 day');
  assert.equal(pure.qhInboxWindowLabel({ days: 7 }), '7 days');
  assert.equal(pure.qhInboxWindowLabel({}), null);
});

test('the badge counts every row, the chips count each kind', () => {
  assert.equal(pure.qhInboxCount(ST), 5);
  assert.equal(pure.qhInboxCount({}), 0);
  assert.deepEqual(pure.qhInboxKindCounts(pure.qhInboxRows(ST)), { all: 5, query: 2, manual: 1, access: 1, window: 1, change: 0 });
});

test('the default sort puts the longest wait first', () => {
  const rows = pure.qhInboxRows(ST);
  const cols = pure.qhInboxCols(true);
  const out = pure.qhTableApply(rows, cols, { filters: {}, sort: pure.QH_INBOX_DEFAULT_SORT });
  assert.deepEqual(out.map(r => r.key), ['manual:m1', 'window:ar_1', 'access:er_1', 'query:q2', 'query:q1']);
});

test('Kind, Who, Connection / DB, Tier and Status filter', () => {
  const rows = pure.qhInboxRows(ST);
  const cols = pure.qhInboxCols(false);
  const keys = (filters) => pure.qhTableApply(rows, cols, { filters, sort: null }).map(r => r.key);
  assert.deepEqual(keys({ kind: { text: '', picked: ['Query'] } }), ['query:q1', 'query:q2']);
  assert.deepEqual(keys({ who: { text: 'dev.one', picked: [] } }), ['query:q1'], 'the handle is searchable');
  assert.deepEqual(keys({ who: { text: 'ece', picked: [] } }), ['window:ar_1']);
  assert.deepEqual(keys({ target: { text: 'pay', picked: [] } }), ['query:q2', 'manual:m1', 'access:er_1']);
  assert.deepEqual(keys({ tier: { text: '', picked: ['DDL'] } }), ['query:q2', 'manual:m1']);
  assert.deepEqual(keys({ status: { text: '', picked: ['Asked the requester'] } }), ['access:er_1']);
  const kinds = pure.qhTableOptions(rows, cols, { filters: {} }, 'kind').map(o => [o.value, o.n]);
  assert.deepEqual(kinds, [['Access', 1], ['Auto-approve', 1], ['Query', 2], ['Run manually', 1]]);
  assert.equal(cols.length, 6);
  assert.equal(pure.qhInboxCols(true)[0].key, 'sel');
});

test('after a decision the next row opens, else the one before', () => {
  assert.equal(pure.qhInboxNextKey(['a', 'b', 'c'], 'a'), 'b');
  assert.equal(pure.qhInboxNextKey(['a', 'b', 'c'], 'c'), 'b');
  assert.equal(pure.qhInboxNextKey(['a'], 'a'), null);
  assert.equal(pure.qhInboxNextKey(['a', 'b'], 'x'), 'a');
  assert.equal(pure.qhInboxNextKey([], 'x'), null);
});

test('the hash names a kind, and the link line counts it', () => {
  assert.equal(pure.qhInboxKindFromHash('#admin/inbox?kind=access'), 'Access');
  assert.equal(pure.qhInboxKindFromHash('#admin/inbox?kind=window'), 'Auto-approve');
  assert.equal(pure.qhInboxKindFromHash('#admin/inbox?kind=nope'), null);
  assert.equal(pure.qhInboxKindFromHash('#admin/inbox'), null);
  assert.equal(pure.qhInboxLinkSay(0, 'access request'), '');
  assert.equal(pure.qhInboxLinkSay(1, 'access request'), '1 access request waits in Requests and approvals.');
  assert.equal(pure.qhInboxLinkSay(2, 'access request'), '2 access requests wait in Requests and approvals.');
});

test('the access reason loses the server and tier prefixes only', () => {
  assert.equal(pure.qhErReason('[server: x] [requested tier: RO] Look.'), 'Look.');
  assert.equal(pure.qhErReason('Plain [server: x] text.'), 'Plain [server: x] text.');
  assert.equal(pure.qhErReason(null), '');
});

test('a row that cannot go in a batch has no checkbox', async () => {
  // 2026-12-07: a disabled box on a "Run manually" row looked clickable.
  const { readFileSync } = await import('node:fs');
  const src = readFileSync(new URL('../src/qh-admin-inbox.jsx', import.meta.url), 'utf8');
  const sel = src.slice(src.indexOf("case 'sel':"), src.indexOf("case 'kind':"));
  assert.match(sel, /if \(r\.kind !== 'query' \|\| r\.ddl\) return null;/);
  assert.doesNotMatch(sel, /disabled/);
});
