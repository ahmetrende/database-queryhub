// The editor action bar after the 2026-12-05 redesign. The operator found the
// bar confusing. Four changes:
//   1  Explain has a plan-tree icon, not a magnifier with a plus.
//   2  One chip answers "can I run this?" in words. The tier code badge, the
//      person's own tier badge and the "exceeds your grant" warning are gone.
//   3  The web Batch button and its dialog are gone. Fleet run is now
//      "Run on several databases", for admins only.
//   4  A PROD tab is tinted (tab-env-colour.test.mjs).
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, sliceFunction, web, jsdomOpts } from './_mount.mjs';

const app = web('qh-app.jsx');

// ---------- the verdict words ----------

const win = bareWindow();
loadInto(win, 'qh-data.jsx');

test('a covered query says its tier in a word and "allowed"', () => {
  const v = win.qhTierVerdict('RW', 'RW', false, 'orders-prod / orders');
  assert.equal(v.ok, true);
  assert.equal(v.text, 'Write · allowed');
  assert.equal(v.short, 'Write');
  assert.equal(v.title, 'This query changes data. You have Read/write on orders-prod / orders.');
  assert.equal(win.qhTierVerdict('RO', 'DDL', false, '').text, 'Read · allowed');
  assert.equal(win.qhTierVerdict('RO', 'DDL', false, '').title, 'This query only reads data. You have Schema change.');
});

test('a query above the grant says what it needs and what you have', () => {
  const v = win.qhTierVerdict('DDL', 'RW', true, 'orders-prod / orders');
  assert.equal(v.ok, false);
  assert.equal(v.text, 'Schema change · needs DDL, you have Read/write');
  assert.equal(v.short, 'Needs DDL');
  assert.equal(v.title, 'This query changes the schema. You have Read/write on orders-prod / orders.');
});

test('the verdict follows the server flag, not a local rank', () => {
  // The server decides tierExceedsGrant. A super-admin's RO grant does not
  // stop a DDL statement, so the server says it does not exceed.
  assert.equal(win.qhTierVerdict('DDL', 'RO', false, '').ok, true);
});

// ---------- the mounted bar ----------

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx'];
function mountBar(extra) {
  const ui = page(FILES);
  const w = ui.win;
  w.useRef = ui.React.useRef; w.useState = ui.React.useState; w.useEffect = ui.React.useEffect;
  sliceFunction('qh-app.jsx', 'qhActionBarOverflows', w); sliceFunction('qh-app.jsx', 'qhFitActionBar', w);
  w.QH_KBD = { run: 'Ctrl Enter', newq: '', wrap: '', stmt: '' };
  w.MaskToggle = w.MaskToggle || (() => null);
  const Bar = sliceFunction('qh-app.jsx', 'ActionBar', w);
  const fleet = [];
  const props = { pickHint: false, redacted: 0, onRevealRedacted: () => {}, why: '', onWhy: () => {},
    conn: { id: 'c1', name: 'orders-prod', env: 'production' }, db: { id: 'orders', name: 'orders', tier: 'RW' }, connAlias: 'c1', dbAlias: 'orders', dbTier: 'RW',
    classify: { tier: 'DDL', empty: false, multi: false, statements: [] }, pii: { columns: [], star: false }, autoApprove: false, tierExceedsGrant: true,
    busy: false, status: null, hasSql: true, onPrimary: () => {}, killed: false, riskHints: [], riskTop: 'low', onExplain: () => {},
    isAdminUser: true, onOpenFleet: () => fleet.push(1),
    schedOpen: false, setSchedOpen: () => {}, onSchedule: () => {}, onCancelRun: () => {}, isSuper: false, unmasked: false,
    onUnmask: () => {}, runOnConn: null, runOn: null, onRunOn: () => {}, selLines: 0, onSave: () => {}, canSave: true, ...extra };
  ui.render(ui.React.createElement(Bar, props));
  return { ...ui, fleet };
}

test('one red chip says the query needs more than the grant', jsdomOpts, () => {
  const b = mountBar();
  const chips = b.doc.querySelectorAll('.qh-verdict');
  assert.equal(chips.length, 1);
  assert.ok(chips[0].classList.contains('is-over'));
  assert.equal(chips[0].querySelector('.qh-sec-label').textContent, 'Schema change · needs DDL, you have Read/write');
  assert.equal(chips[0].title, 'This query changes the schema. You have Read/write on orders-prod / orders.');
  assert.equal(b.doc.querySelector('.qh-grant-warn'), null, 'the separate warning is gone');
  assert.equal(b.doc.querySelector('.qh-target-tier'), null, 'the own-tier badge is gone');
  assert.equal(b.doc.querySelector('.qh-target-db').title, 'You have Read/write on orders-prod / orders');
});

test('a covered query shows a green chip', jsdomOpts, () => {
  const b = mountBar({ classify: { tier: 'RW', empty: false, multi: false, statements: [] }, tierExceedsGrant: false });
  const chip = b.doc.querySelector('.qh-verdict');
  assert.ok(chip.classList.contains('is-ok'));
  assert.equal(chip.querySelector('.qh-sec-label').textContent, 'Write · allowed');
});

test('Explain has the plan-tree icon and a frame', jsdomOpts, () => {
  const b = mountBar({ classify: { tier: 'RO', empty: false, multi: false, statements: [] }, tierExceedsGrant: false });
  const ex = [...b.doc.querySelectorAll('.qh-ab-actions button')].find(x => x.textContent === 'Explain');
  assert.ok(ex.classList.contains('qh-ab-framed'));
  assert.equal(ex.querySelectorAll('svg rect').length, 3, 'three plan nodes');
  assert.equal(ex.querySelector('svg circle'), null, 'no magnifier');
});

test('there is no Batch button, and admins see "Run on several databases"', jsdomOpts, () => {
  const b = mountBar();
  const labels = [...b.doc.querySelectorAll('.qh-ab-actions button')].map(x => x.textContent);
  assert.deepEqual(labels, ['Explain', 'Run on several databases', 'Schedule', 'Save']);
  const run = [...b.doc.querySelectorAll('.qh-ab-actions button')][1];
  assert.equal(run.title, 'Run this query on several databases with one approval. Admins only.');
  b.click(run);
  assert.equal(b.fleet.length, 1);
  const dev = mountBar({ isAdminUser: false });
  assert.deepEqual([...dev.doc.querySelectorAll('.qh-ab-actions button')].map(x => x.textContent), ['Explain', 'Schedule', 'Save']);
});

// ---------- the app ----------

test('the web Batch path is gone; Slack keeps /sql batch on the server', () => {
  assert.doesNotMatch(app, /function BatchModal\(/);
  assert.doesNotMatch(app, /const submitBatch = /);
  assert.doesNotMatch(app, /setBatchOpen|onOpenBatch|tabCount=/);
  // The run on several databases still goes through POST /queries/batch.
  assert.match(app, /qhApi\.submitBatch\(\{ items, justification: \(fleetWhy \|\| ''\)\.trim\(\) \|\| null, fleet: true, onFailure \}\)/);
});

test('the run on several databases has one name everywhere', () => {
  assert.equal(win.qhBundleTitle('fleet', '7'), 'Several databases B#7');
  assert.equal(win.qhBundleTitle('batch', '7'), 'Batch B#7', 'a Slack batch keeps its name');
  assert.match(app, /<div className="qh-modal-title">Run on several databases<\/div>/);
  assert.doesNotMatch(app, /'Fleet run|>Fleet run<|fleet run\./);
});
