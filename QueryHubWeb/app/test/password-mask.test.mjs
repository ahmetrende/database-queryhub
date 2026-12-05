// Password literals never reach the server in plain text (workspace sync).
//
// The shared cases in tests/fixtures/password_mask_cases.json also run against
// the Python original, query_safety.mask_password_literals. The browser keeps
// the real text. The merge base must be the masked text that was sent, or the
// next page start takes the mask back into this browser.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { bareWindow, loadInto } from './_load.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = resolve(HERE, '..', 'src');
const CASES = JSON.parse(readFileSync(resolve(HERE, '..', '..', '..', 'tests', 'fixtures', 'password_mask_cases.json'), 'utf8'));
const MASK = "'***REDACTED***'";

const w = bareWindow();
w.fetch = async () => ({ status: 200, ok: true, json: async () => ({ version: 1 }) });
loadInto(w, 'qh-api.jsx');
loadInto(w, 'qh-data.jsx');
const { qhMaskPasswordLiterals, qhMaskPasswordsIn, QH_PASSWORD_MASK, qhWsSyncStart, qhWorkspaceSlim, qhParseWorkspace, qhMergeWorkspace } = w;

const tab = (id, sql) => ({ id, name: 'Q ' + id, sql, conn: 'c1', db: 'd1' });

test('the JS mask is the server mask', () => {
  assert.equal(QH_PASSWORD_MASK, MASK);
});

for (const c of CASES) {
  test('shared case: ' + c.name, () => {
    assert.equal(qhMaskPasswordLiterals(c.input), c.expected);
  });
}

test('the walker masks string values and leaves keys and non-strings alone', () => {
  const key = "PASSWORD 'k'";
  const data = { [key]: 'v', n: 5, b: true, z: null, tabs: [{ sql: "ALTER ROLE a PASSWORD 'Secret1'" }, 3, ['CREATE LOGIN a WITH PASSWORD = N\'p2\'']] };
  const out = qhMaskPasswordsIn(data);
  assert.equal(out[key], 'v');
  assert.deepEqual([out.n, out.b, out.z], [5, true, null]);
  assert.equal(out.tabs[0].sql, 'ALTER ROLE a PASSWORD ' + MASK);
  assert.equal(out.tabs[1], 3);
  assert.equal(out.tabs[2][0], 'CREATE LOGIN a WITH PASSWORD = ' + MASK);
  // The input keeps the real text.
  assert.equal(data.tabs[0].sql, "ALTER ROLE a PASSWORD 'Secret1'");
});

test('workspacePut sends masked data, for the workspace and for prefs', async () => {
  const calls = [];
  const win = bareWindow();
  win.fetch = async (url, opts) => { calls.push({ url, opts }); return { status: 200, ok: true, json: async () => ({ version: 1 }) }; };
  loadInto(win, 'qh-data.jsx');
  const api = loadInto(win, 'qh-api.jsx').qhApi;
  const data = qhWorkspaceSlim([tab('t1', "ALTER ROLE app PASSWORD 'Secret1'")], 't1', 1);
  await api.workspacePut('workspace', data, 0);
  await api.workspacePut('prefs', { 'qh.note.v1': "ALTER ROLE a PASSWORD 'Secret2'" }, 0, { keepalive: true });
  for (const c of calls) assert.doesNotMatch(c.opts.body, /Secret/);
  assert.equal(JSON.parse(calls[0].opts.body).data.tabs[0].sql, 'ALTER ROLE app PASSWORD ' + MASK);
  assert.equal(JSON.parse(calls[1].opts.body).data['qh.note.v1'], 'ALTER ROLE a PASSWORD ' + MASK);
  // The caller's object keeps the real text.
  assert.equal(data.tabs[0].sql, "ALTER ROLE app PASSWORD 'Secret1'");
});

test('qh-app.jsx: the base saved after a PUT and the 409 plan use the masked data that was sent', () => {
  const app = readFileSync(resolve(SRC, 'qh-app.jsx'), 'utf8');
  const block = app.slice(app.indexOf('const wsUserKey = '), app.indexOf('const forgetServerWorkspace'));
  assert.match(block, /const sentRec = qhParseWorkspace\(qhMaskPasswordsIn\(data\)\);/);
  assert.match(block, /wsKeepBase\(Number\(r && r\.version\) \|\| s\.version \+ 1, sentRec\)/);
  assert.match(block, /sent: sentRec,/);
  assert.doesNotMatch(block, /wsKeepBase\([^)]*qhParseWorkspace\(data\)/);
});

test('page start: the server copy is the masked local text, the local text stays', () => {
  const real = "ALTER ROLE app PASSWORD 'Secret1'";
  const local = { tabs: [tab('t1', real)], activeId: 't1' };
  // What a PUT of the local tabs leaves behind: the server copy and the base.
  const sent = qhMaskPasswordsIn(qhWorkspaceSlim(local.tabs, 't1', 1));
  const base = qhParseWorkspace(sent);
  const server = { enabled: true, version: 2, data: JSON.parse(JSON.stringify(sent)) };
  const plan = qhWsSyncStart(local, server, base, () => 't900');
  assert.equal(plan.action, 'merge');
  assert.deepEqual(plan.merged.tabs.map(t => t.sql), [real]);
  assert.equal(plan.merged.changed, false);
});

test('page start: a tab that another device changed is still taken while the password stays', () => {
  const real = "ALTER ROLE app PASSWORD 'Secret1'";
  const local = { tabs: [tab('t1', real), tab('t2', 'select 2')], activeId: 't1' };
  const base = qhParseWorkspace(qhMaskPasswordsIn(qhWorkspaceSlim(local.tabs, 't1', 1)));
  const theirs = qhMaskPasswordsIn(qhWorkspaceSlim([tab('t1', real), tab('t2', 'select 2 remote')], 't1', 2));
  const plan = qhWsSyncStart(local, { enabled: true, version: 3, data: theirs }, base, () => 't900');
  assert.deepEqual(plan.merged.tabs.map(t => t.sql), [real, 'select 2 remote']);
});

test('page start: an UNMASKED base would take the mask (why the base is masked)', () => {
  const real = "ALTER ROLE app PASSWORD 'Secret1'";
  const local = { tabs: [tab('t1', real)], activeId: 't1' };
  const unmaskedBase = qhParseWorkspace(qhWorkspaceSlim(local.tabs, 't1', 1));
  const theirs = qhParseWorkspace(qhMaskPasswordsIn(qhWorkspaceSlim(local.tabs, 't1', 1)));
  const merged = qhMergeWorkspace(unmaskedBase, local, theirs, () => 't900');
  assert.equal(merged.tabs[0].sql, 'ALTER ROLE app PASSWORD ' + MASK);
});
