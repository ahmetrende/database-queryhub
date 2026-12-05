// One bug class: an action runs against a target (connection, database, schema
// or SQL text) that is not the one the person saw or submitted. Every path that
// sends SQL with a target is pinned here: resubmit, related rows, Plan, saved and
// restored workspaces, the params dialog, the confirm re-send and the fleet run.
// qh-app.jsx renders the whole app when it loads, so the app paths are pinned by
// source text and the pure helpers and the fleet modal are run for real.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, sliceFunction, web, jsdomOpts as opts } from './_mount.mjs';

const D = loadInto(bareWindow(), 'qh-data.jsx');
const APP = web('qh-app.jsx');
const between = (a, b) => {
  const i = APP.indexOf(a);
  assert.ok(i >= 0, a + ' is in qh-app.jsx');
  const j = APP.indexOf(b, i + a.length);
  assert.ok(j > i, b + ' follows ' + a);
  return APP.slice(i, j);
};

// ---------- item 8: Edit and resubmit ----------

test('resubmit uses the submitted SQL, target and schema, not the editor', () => {
  const tab = { name: 'q', sql: 'EDITED', conn: 'other', db: 'otherdb', schema: 'other_s',
    ranSql: 'SUBMITTED', ranConn: 'prod', ranDb: 'app', ranSchema: 'sales' };
  const o = D.qhResubmitOver(tab);
  assert.deepEqual([o.sql, o.conn, o.db, o.schema], ['SUBMITTED', 'prod', 'app', 'sales']);
});

test('resubmit: a ran connection never mixes with the editor database', () => {
  const o = D.qhResubmitOver({ sql: 'E', conn: 'c2', db: 'd2', ranSql: 'S', ranConn: 'c1', ranDb: null });
  assert.deepEqual([o.conn, o.db], ['c1', null]);
});

test('resubmit from a History row keeps its own schema; a tab that never ran uses its editor', () => {
  assert.equal(D.qhResubmitOver({ sql: 'x', conn: 'c', db: 'd', defaultSchema: 'hist' }).schema, 'hist');
  const o = D.qhResubmitOver({ sql: 'x', conn: 'c', db: 'd', schema: 'ed' });
  assert.deepEqual([o.sql, o.schema], ['x', 'ed']);
});

test('a tab opened from History or from a Waiting row carries the run schema', () => {
  const t = D.qhHistoryRunTab({ id: 5, sql: 'select 1', conn: 'c', db: 'd' }, { defaultSchema: 'sales', sql: 'select 1', connectionId: 'c', databaseId: 'd' });
  assert.deepEqual([t.schema, t.ranSchema], ['sales', 'sales']);
  const p = D.qhPendingRequests([{ id: 't1', status: 'pending', qid: '9', sql: 'EDITED', conn: 'c2', db: 'd2', ranSql: 'SUB', ranConn: 'c1', ranDb: 'd1', ranSchema: 's' }], []);
  assert.deepEqual([p[0].sql, p[0].conn, p[0].db, p[0].schema], ['SUB', 'c1', 'd1', 's']);
  const own = between('const openPending = ', 'const resubmitFrom');
  assert.match(own, /ranSql: p\.sql/);
  assert.match(own, /ranSchema: p\.schema/);
});

test('a submit stores the schema it sent, and a Bundle item opens with its schema', () => {
  assert.match(APP, /ranSql: sqlOverride \|\| cur\.sql, ranDb: cur\.db, ranSchema: defSchema/);
  assert.match(between('const openBundleItem', 'const nameBundleTab'), /ranSchema: \(s && s\.defaultSchema\)/);
});

// ---------- item 9: the schema reaches the server ----------

function apiCalls() {
  const win = bareWindow();
  const calls = [];
  win.fetch = async (url, init) => { calls.push({ url: String(url), body: init && init.body ? JSON.parse(init.body) : null }); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; };
  return { api: loadInto(win, 'qh-api.jsx').qhApi, calls };
}

test('Plan sends the schema to /explain/with-schema, and no schema to /explain', async () => {
  const { api, calls } = apiCalls();
  await api.explain({ connectionId: 'c', databaseId: 'd', sql: 'select 1', defaultSchema: 'sales' });
  await api.explain({ connectionId: 'c', databaseId: 'd', sql: 'select 1' });
  assert.match(calls[0].url, /\/explain\/with-schema$/);
  assert.equal(calls[0].body.defaultSchema, 'sales');
  assert.match(calls[1].url, /\/explain$/);
  assert.match(between('const explain = async', 'const cancelRun'), /defaultSchema: planSchema/);
});

test('saving a workspace sends tab schemas to /sessions/with-schema only when one is set', async () => {
  const { api, calls } = apiCalls();
  await api.saveSessionSrv({ name: 'w', tabs: [{ name: 'a', sql: 's', connectionId: 'c', databaseId: 'd', defaultSchema: 'sales' }] });
  await api.saveSessionSrv({ name: 'w', tabs: [{ name: 'a', sql: 's', connectionId: 'c', databaseId: 'd' }] });
  assert.match(calls[0].url, /\/sessions\/with-schema$/);
  assert.equal(calls[0].body.tabs[0].defaultSchema, 'sales');
  assert.match(calls[1].url, /\/sessions$/);
});

test('save and restore of a workspace carry the tab schema', () => {
  const save = between('const saveNamedSession', 'const restoreSession');
  assert.match(save, /defaultSchema: ds/);
  assert.match(save, /defaultSchema: t\.defaultSchema/);
  assert.match(between('const restoreSession', 'const deleteSession'), /schema: typeof t\.defaultSchema === 'string'/);
});

test('related rows open on the target where the result ran, with its schema', () => {
  const rt = D.qhResultTarget({ conn: 'now', db: 'nowdb', schema: 'ed', ranConn: 'ran', ranDb: 'randb', ranSchema: 'sales' });
  assert.deepEqual(rt, { conn: 'ran', db: 'randb', schema: 'sales' });
  assert.deepEqual(D.qhResultTarget({ conn: 'a', db: 'b', schema: 'c' }), { conn: 'a', db: 'b', schema: 'c' });
  const fn = between('const openSqlTab', 'const [sideWidth');
  assert.match(fn, /qhResultTarget\(tab\)/);
  assert.doesNotMatch(fn, /conn: tab\.conn/);
  assert.match(fn, /schema: rt\.schema/);
});

// ---------- item 10: fleet ----------

const PAIRS = [{ key: 'a|x', connectionId: 'a', databaseId: 'x', alias: 'exc-a', engine: 'PostgreSQL', env: 'production', tier: 'RW', tags: {}, owners: [] }];
function mountFleet(tab, connections) {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx']);
  const w = ui.win;
  w.useState = ui.React.useState; w.useEffect = ui.React.useEffect;
  const classified = [];
  w.qhApi = { adminConnections: () => Promise.resolve({ connections: [] }),
    classify: (b) => { classified.push(b.sql); return Promise.resolve({ tier: 'RW' }); } };
  w.qhFleetPairs = () => PAIRS; w.qhFleetFilter = (p) => p; w.qhFleetCovers = () => true;
  w.qhFleetDefaultOnFailure = () => 'stop'; w.qhNeedsWhyWhenReviewed = () => false;
  const Fleet = sliceFunction('qh-app.jsx', 'FleetModal', w);
  const draw = (t) => ui.render(ui.React.createElement(Fleet, { tab: t, connections, onClose() {}, recent: [], onSubmit: () => Promise.resolve(null) }));
  draw(tab);
  return { ...ui, draw, classified };
}
const PG = [{ id: 'a', engine: 'PostgreSQL 16', databases: [{ id: 'x' }] }];

test('the fleet window says the tab schema is ignored, only when the tab has one', opts, async () => {
  const ui = mountFleet({ id: 't1', conn: 'a', db: 'x', sql: 'select 1', schema: 'sales' }, PG);
  await ui.flush();
  assert.match(ui.doc.querySelector('.qh-fleetm-schema').textContent, /ignores the default schema of this tab \(sales\)/);
  const none = mountFleet({ id: 't1', conn: 'a', db: 'x', sql: 'select 1' }, PG);
  await none.flush();
  assert.equal(none.doc.querySelector('.qh-fleetm-schema'), null);
});

test('the fleet tier decision follows the current tab', opts, async () => {
  const ui = mountFleet({ id: 't1', conn: 'a', db: 'x', sql: 'select 1' }, PG);
  await ui.flush();
  ui.draw({ id: 't1', conn: 'a', db: 'x', sql: 'drop table t' });
  await ui.flush();
  assert.deepEqual(ui.classified, ['select 1', 'drop table t'], 'a changed tab is classified again');
});

test('the fleet run is refused when the tab changed under the window', () => {
  assert.notEqual(D.qhFleetTabKey({ id: 't', conn: 'a', db: 'x', sql: 's' }), D.qhFleetTabKey({ id: 't', conn: 'b', db: 'x', sql: 's' }));
  assert.notEqual(D.qhFleetTabKey({ id: 't', conn: 'a', db: 'x', sql: 's' }), D.qhFleetTabKey({ id: 't', conn: 'a', db: 'x', sql: 's2' }));
  assert.notEqual(D.qhFleetTabKey({ id: 't', conn: 'a', db: 'x', sql: 's', schema: 'p' }), D.qhFleetTabKey({ id: 't', conn: 'a', db: 'x', sql: 's', schema: 'q' }));
  const fleet = between('const submitFleet = ', 'const refreshScheduled');
  assert.ok(fleet.indexOf('qhFleetTabKey(tab)') >= 0 && fleet.indexOf('qhFleetTabKey(tab)') < fleet.indexOf('qhApi.submitBatch('));
  assert.match(APP, /setFleetOpen\(qhFleetTabKey\(tab\)\)/);
});

// ---------- item 11: params dialog (and the confirm re-send) ----------

test('the params dialog remembers the target it opened on and Continue refuses a moved tab', () => {
  assert.match(APP, /targetKey: qhTargetKey\(cur\)\s*\}\);/);
  const go = between('const paramAskGo', 'const paramAskCancel');
  const check = go.indexOf('qhTargetKey(now) !== a.targetKey');
  assert.ok(check >= 0, 'the check exists');
  assert.ok(check < go.indexOf('submitToServer('), 'the check is before the send');
  assert.match(go, /Nothing was sent/);
});

test('the target key sees a moved connection, database or schema', () => {
  const base = { conn: 'a', db: 'x', schema: 's' };
  const k = D.qhTargetKey(base);
  assert.equal(D.qhTargetKey({ ...base, sql: 'other text' }), k, 'the SQL text is not part of the target');
  for (const over of [{ conn: 'b' }, { db: 'y' }, { schema: 't' }, { schema: null }]) {
    assert.notEqual(D.qhTargetKey({ ...base, ...over }), k, JSON.stringify(over));
  }
});

test('the destructive confirm re-send refuses a moved tab as well', () => {
  assert.match(APP, /reasons, targetKey: qhTargetKey\(cur\)/);
  const go = between('const confirmRunGo', 'const paramAskGo');
  assert.ok(go.indexOf('qhTargetKey(now) !== c.targetKey') >= 0);
  assert.ok(go.indexOf('qhTargetKey(now) !== c.targetKey') < go.indexOf('submitToServer('));
});
