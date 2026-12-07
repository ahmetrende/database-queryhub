// 2026-12-07: the Messages tab as one list. The steps carry what the tagged
// server lines said; only the lines the steps do not show stay below them.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const pure = loadInto(bareWindow(), 'qh-data.jsx');

function mount(View, props) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>',
                        { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage', 'location', 'history']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx', 'qh-home.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win[View], props(win))));
  const doc = win.document;
  return { doc, all: (sel) => [...doc.querySelectorAll(sel)] };
}

const TL = [
  { step: 'sent', at: '2026-12-07T13:50:45.107Z', time: '2026-12-07 16:50:45.107' },
  { step: 'decided', at: '2026-12-07T13:50:45.107Z', time: '2026-12-07 16:50:45.107', outcome: 'approved', by: 'QueryHub', detail: 'super-admin access' },
  { step: 'started', at: '2026-12-07T13:50:45.585Z', time: '2026-12-07 16:50:45.585' },
  { step: 'finished', at: '2026-12-07T13:50:46.851Z', time: '2026-12-07 16:50:46.851', outcome: 'completed', detail: '4 GRANT, 2 ALTER, DO' },
];
const MSGS = [
  { kind: 'info', step: 'classified', time: '2026-12-07 16:50:45.107', text: 'Classified as DDL (schema change). 7 statements.' },
  { kind: 'info', step: 'sent', time: '2026-12-07 16:50:45.107', text: 'Submitted DDL query as request #20208.' },
  { kind: 'ok', step: 'decided', time: '2026-12-07 16:50:45.107', text: 'Auto-approved by QueryHub: super-admin access.' },
  { kind: 'info', step: 'started', time: '2026-12-07 16:50:45.585', text: 'Execution started.' },
  { kind: 'info', step: 'finished', time: '2026-12-07 16:50:46.851', text: '7 statements executed: 4 GRANT, 2 ALTER, DO.' },
  { kind: 'info', time: '2026-12-07 16:50:46.851', text: 'NOTICE (statement 1): Role created: etl_ro_appuser' },
  { kind: 'ok', step: 'finished', time: '2026-12-07 16:50:46.851', text: '0 rows in 1,266 ms.' },
];
const CLS = { tier: 'DDL', statements: new Array(7).fill({ kw: 'GRANT', tier: 'DDL' }), multi: true };

test('qhMessagesSplit keeps only untagged lines and collects details', () => {
  const s = pure.qhMessagesSplit(MSGS.concat([{ kind: 'info', step: 'started', detail: true, text: 'Ran on the replica.' }]));
  assert.equal(s.tagged, true);
  assert.deepEqual(s.rest.map(m => m.text), ['NOTICE (statement 1): Role created: etl_ro_appuser']);
  assert.deepEqual(s.details, { started: ['Ran on the replica.'] });
  assert.equal(pure.qhMessagesSplit([{ kind: 'info', text: 'x' }]).tagged, false);
});

test('qhMessagesCount counts only the lines under the steps', () => {
  assert.equal(pure.qhMessagesCount(MSGS, TL), 1);
  assert.equal(pure.qhMessagesCount(MSGS, null), MSGS.length);
});

test('qhStepRows writes the date once and adds the row count to Finished', () => {
  const rows = pure.qhStepRows(TL, {}, 0);
  assert.deepEqual(rows.map(r => r.clock), ['16:50:45.107', '16:50:45.107', '16:50:45.585', '16:50:46.851']);
  assert.equal(rows[1].detail, 'super-admin access');
  assert.equal(rows[3].detail, '4 GRANT, 2 ALTER, DO · 0 rows');
  assert.equal(pure.qhStepsHead(rows, '20208', CLS), '7 Dec 2026 · Request #20208 · DDL · 7 statements');
  assert.equal(pure.qhDateWords('bad'), '');
  // A row on another day keeps its date.
  const late = TL.slice(0, 2).concat([{ ...TL[2], time: '2026-12-08 09:00:00.000' }]);
  assert.equal(pure.qhStepRows(late, {}, null)[2].clock, '2026-12-08 09:00:00.000');
});

test('MessagesView shows one list: steps with details, then the server lines', opts, () => {
  const ui = mount('MessagesView', () => ({ messages: MSGS, timeline: TL, reqId: '20208', classification: CLS, rowCount: 0 }));
  assert.equal(ui.doc.querySelector('.qh-steps-title').textContent, '7 Dec 2026 · Request #20208 · DDL · 7 statements');
  const texts = ui.all('.qh-msg-text').map(n => n.textContent);
  assert.deepEqual(texts, ['NOTICE (statement 1): Role created: etl_ro_appuser']);
  assert.equal(ui.all('.qh-msgs-sub').length, 1);
  const fin = ui.doc.querySelector('[data-step="finished"] .qh-step-detail').textContent;
  assert.equal(fin, '· 4 GRANT, 2 ALTER, DO · 0 rows');
  assert.equal(ui.doc.querySelector('[data-step="decided"] .qh-step-detail').textContent, '· super-admin access');
});

test('MessagesView keeps the old layout for an older server', opts, () => {
  const old = MSGS.map(({ step, ...m }) => m);
  const ui = mount('MessagesView', () => ({ messages: old, timeline: TL, reqId: '20208', classification: CLS, rowCount: 0 }));
  assert.equal(ui.doc.querySelector('.qh-steps-title').textContent, 'Steps');
  assert.equal(ui.all('.qh-msg-text').length, old.length);
  assert.equal(ui.all('.qh-msgs-sub').length, 0);
});
