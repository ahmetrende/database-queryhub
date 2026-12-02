// A new tab gets a new id, also when an open tab has an id of another form.
// Asked on 2026-12-03, after a tab opened from the tree did not open on a click.
//
//   * The tab counter took all the digits of every open tab id. A tab saved by
//     another client as 'tab-1796249810338-1-ba17e409d7cb2b44' gave 1.79e+22,
//     which is past 2^53. `TAB_SEQ++` then did not change the value, so every
//     new tab got the id 't1.7962498103381175e+22'. Two tabs with one id share a
//     React key, lose their " 2" name number, and a click selects the first one.
//   * `qhTabSeqOf` takes a number only from the 't<n>' form, and only while it
//     is a safe integer. All three counter sites use it.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { sliceFunction, web } from './_mount.mjs';

const LONG = 'tab-1796249810338-1-ba17e409d7cb2b44';

const { qhTabSeqOf, qhMergeWorkspace } = loadInto(bareWindow(), 'qh-data.jsx');

// ---------- the rule ----------

test('only a t<n> id with a safe integer gives a number', () => {
  assert.equal(qhTabSeqOf('t1'), 1);
  assert.equal(qhTabSeqOf('t42'), 42);
  assert.equal(qhTabSeqOf(LONG), 0, 'another form gives nothing');
  assert.equal(qhTabSeqOf('t' + '9'.repeat(20)), 0, 'past 2^53 gives nothing');
  assert.equal(qhTabSeqOf('t1.7962498103381175e+22'), 0, 'the id the bug made gives nothing');
  assert.equal(qhTabSeqOf('welcome'), 0);
  assert.equal(qhTabSeqOf('whatsnew'), 0);
  assert.equal(qhTabSeqOf('bundle-123'), 0);
  assert.equal(qhTabSeqOf('t'), 0);
  assert.equal(qhTabSeqOf(''), 0);
  assert.equal(qhTabSeqOf(null), 0);
  assert.equal(qhTabSeqOf(undefined), 0);
});

// ---------- load the saved tabs, then open two new ones ----------

function appWindow(saved) {
  const store = new Map([['qh.workspace.v1', JSON.stringify(saved)]]);
  const win = loadInto(bareWindow(), 'qh-data.jsx');
  win.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
  win.TAB_SEQ = 3;
  win.QH_WS_KEY = 'qh.workspace.v1';
  win.QH_WS_TTL = 30 * 24 * 3600 * 1000;
  sliceFunction('qh-app.jsx', 'freshTab', win);
  sliceFunction('qh-app.jsx', 'qhLoadWorkspace', win);
  return win;
}

test('a saved tab with a long id does not stop the counter', () => {
  const now = Date.now();
  const win = appWindow({ tabs: [
    { id: LONG, name: 'users (prod-main)', sql: '', conn: 'c1', db: 'd1', touchedAt: now },
    { id: 't7', name: 'Report', sql: 'SELECT 1', conn: 'c1', db: 'd1', touchedAt: now },
  ], activeId: LONG });
  const ws = win.qhLoadWorkspace();
  assert.equal(ws.tabs.length, 2);
  assert.equal(ws.activeId, LONG, 'the saved tab keeps its id');
  assert.equal(win.TAB_SEQ, 8, 'the counter passes t7 and ignores the long id');
  const a = win.freshTab();
  const b = win.freshTab();
  assert.equal(a.id, 't8');
  assert.equal(b.id, 't9');
  assert.ok(Number.isSafeInteger(win.TAB_SEQ));
});

test('only long ids saved: new tabs still count from the start', () => {
  const now = Date.now();
  const win = appWindow({ tabs: [
    { id: LONG, name: 'A', sql: '', conn: 'c1', db: 'd1', touchedAt: now },
    { id: 'tab-1796249810400-2-0123456789abcdef', name: 'B', sql: '', conn: 'c1', db: 'd1', touchedAt: now },
  ], activeId: LONG });
  win.qhLoadWorkspace();
  const ids = [win.freshTab().id, win.freshTab().id, win.freshTab().id];
  assert.deepEqual(ids, ['t3', 't4', 't5']);
});

// ---------- the merge of two browser tabs ----------

test('two conflict copies next to a long id get two different ids', () => {
  const t = (id, sql) => ({ id, name: 'Report', sql, conn: 'c1', db: 'd1' });
  const ws = (tabs) => ({ tabs, activeId: tabs[0].id });
  const base = ws([t(LONG, 'x'), t('t2', 'a'), t('t3', 'b')]);
  const mine = ws([t(LONG, 'x'), t('t2', 'mine a'), t('t3', 'mine b')]);
  const theirs = ws([t(LONG, 'x'), t('t2', 'their a'), t('t3', 'their b')]);
  // No newId: the merge counts on its own. Before the fix the second copy
  // looped for ever, because ++seq on 1.79e+22 gave the same id again.
  const merged = qhMergeWorkspace(base, mine, theirs);
  const ids = merged.tabs.map(x => x.id);
  assert.equal(new Set(ids).size, ids.length, 'all ids differ');
  assert.deepEqual(ids.filter(id => !['t2', 't3', LONG].includes(id)).sort(), ['t4', 't5']);
});

// ---------- every counter site uses the rule ----------

test('no counter site takes all the digits of a tab id', () => {
  const app = web('qh-app.jsx');
  const data = web('qh-data.jsx');
  assert.doesNotMatch(app, /parseInt\(String\(t\.id\)\.replace/);
  assert.doesNotMatch(data, /parseInt\(String\(id\)\.replace/);
  assert.match(app, /const tabs = fresh\.map\(t => \{ const n = qhTabSeqOf\(t\.id\);/, 'the load of the saved tabs');
  assert.match(app, /const wsBumpSeq = \(list\) => list\.forEach\(t => \{\s*const n = qhTabSeqOf\(t\.id\);/, 'tabs from the other browser tab');
  assert.match(data, /ids\.forEach\(id => \{ const n = qhTabSeqOf\(id\);/, 'the merge');
});
