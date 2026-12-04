// The Run button counts the run time (2026-12-04, item USR-035 of the IdP
// comparison). While the query runs, the button says "Running · 0:12": the
// time since the 'started' step of the request timeline, once a second.
import test from 'node:test';
import assert from 'node:assert/strict';

import { loadInto, bareWindow } from './_load.mjs';
import { page, sliceFunction, web, jsdomOpts } from './_mount.mjs';

const D = loadInto(bareWindow(), 'qh-data.jsx');

test('qhRunStartedAt reads the started step', () => {
  const at = '2026-12-04T10:00:00.000Z';
  assert.equal(D.qhRunStartedAt([{ step: 'sent', at: '2026-12-04T09:59:00Z' }, { step: 'started', at }]), at);
  assert.equal(D.qhRunStartedAt([{ step: 'sent', at }]), null, 'not started yet');
  assert.equal(D.qhRunStartedAt([{ step: 'started', at: 'soon' }]), null, 'a time that does not parse');
  assert.equal(D.qhRunStartedAt(null), null);
});

test('qhRunClock gives m:ss', () => {
  const t0 = Date.parse('2026-12-04T10:00:00.000Z');
  const at = new Date(t0).toISOString();
  assert.equal(D.qhRunClock(at, t0 + 7400), '0:07');
  assert.equal(D.qhRunClock(at, t0 + 134000), '2:14');
  assert.equal(D.qhRunClock(at, t0 + 4503000), '75:03', 'minutes go past 59');
  assert.equal(D.qhRunClock(at, t0 - 5000), '0:00', 'a browser clock behind the server never goes negative');
  assert.equal(D.qhRunClock(null, t0), null);
  assert.equal(D.qhRunClock('soon', t0), null);
});

test('the app passes the tab timeline to the action bar', () => {
  const app = web('qh-app.jsx');
  const call = app.slice(app.indexOf('<ActionBar'), app.indexOf('/>', app.indexOf('<ActionBar')));
  assert.match(call, /timeline=\{tab\.timeline \|\| null\}/);
});

// ---------- the action bar ----------

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx'];
function mountBar(extra) {
  const ui = page(FILES);
  const w = ui.win;
  w.useRef = ui.React.useRef; w.useState = ui.React.useState; w.useEffect = ui.React.useEffect;
  sliceFunction('qh-app.jsx', 'qhActionBarOverflows', w); sliceFunction('qh-app.jsx', 'qhFitActionBar', w);
  w.QH_KBD = { run: 'Ctrl Enter', newq: '', wrap: '', stmt: '' };
  w.MaskToggle = w.MaskToggle || (() => null);
  const Bar = sliceFunction('qh-app.jsx', 'ActionBar', w);
  const props = { pickHint: false, redacted: 0, onRevealRedacted: () => {}, why: '', onWhy: () => {}, conn: null, db: null, connAlias: 'c', dbAlias: 'd', dbTier: 'RW',
    classify: { tier: 'RO', empty: false, multi: false, statements: [] }, pii: { columns: [], star: false }, autoApprove: true, tierExceedsGrant: false,
    busy: false, status: null, hasSql: true, onPrimary: () => {}, killed: false, riskHints: [], riskTop: 'low', onExplain: () => {}, tabCount: 1,
    onOpenBatch: () => {}, schedOpen: false, setSchedOpen: () => {}, onSchedule: () => {}, onCancelRun: () => {}, isSuper: false, unmasked: false,
    onUnmask: () => {}, runOnConn: null, runOn: null, onRunOn: () => {}, selLines: 0, timeline: null, ...extra };
  ui.render(ui.React.createElement(Bar, props));
  return { ...ui, run: () => ui.doc.querySelector('.qh-run') };
}
const startedAgo = (ms) => [{ step: 'sent', at: new Date(Date.now() - ms - 2000).toISOString() },
  { step: 'started', at: new Date(Date.now() - ms).toISOString() }];

test('a running query shows the time since it started and counts on', jsdomOpts, async () => {
  const b = mountBar({ busy: true, status: 'running', timeline: startedAgo(7200) });
  assert.equal(b.run().textContent, 'Running · 0:07');
  await b.React.act(() => new Promise(r => setTimeout(r, 1100)));
  assert.equal(b.run().textContent, 'Running · 0:08', 'one second later');
  // Unmounting clears the timer, so the test process can end.
  b.render(null);
});

test('without a started step the button keeps the old words', jsdomOpts, () => {
  const label = (extra) => { const b = mountBar(extra); const text = b.run().textContent; b.render(null); return text; };
  assert.equal(label({ busy: true, status: 'running', timeline: null }), 'Running…');
  assert.equal(label({ busy: true, status: 'approved', timeline: startedAgo(3000) }), 'Approved — running…',
    'approved and not yet running: no clock');
  assert.equal(label({ busy: false, status: 'done', timeline: startedAgo(3000) }), 'Run', 'a finished run: no clock');
});
