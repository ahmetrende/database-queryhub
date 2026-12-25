// The kill switch on the approval queue (2026-12-04, IdP parity ADM-062 and
// ADM-063). The person who is about to approve must see that execution is
// paused, and a DBA can pause or resume from the queue.
//
//   * On: a red banner with who, when and why above the queue. A DBA or a
//     super-admin gets "Resume queries", which asks once more in a row.
//   * Off: one quiet line with "Pause all queries…" for a DBA or a
//     super-admin. An admin below that level sees no line.
//   * The pause dialog starts with the stored reason (the server keeps it when
//     the reason is empty) and says so.
//   * The keys row lists A only while A works: not while the switch is on.
//   * The mock keeps the reason sticky, as the server does.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { transformSync } from 'esbuild';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const HERE = dirname(fileURLToPath(import.meta.url));
const DBA = { name: 'Jordan Ray', role: 'dba', isDba: true };
const ADMIN = { name: 'Jordan Ray', role: 'dba', isDba: false };

const ROW = { id: 'q1', submitter: { name: 'Sam Lee', initials: 'SL', slackId: 'U0EXAMPLE001' },
  connectionId: 'prod-main', databaseId: 'orders', env: 'production', tier: 'RO',
  sql: 'SELECT 1;', statements: 1, piiCols: [], estRows: 1, estTables: ['t'],
  reason: 'Check one row.', submittedAt: '2026-10-23T08:00:00Z' };

const ON = { enabled: true, message: 'Replica lag.', by: 'jordan.ray', at: new Date().toISOString() };
const OFF = { enabled: false, message: 'Old incident INC-0042.', by: null, at: null };

function mount(killSwitch, user, toggle) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>',
                        { pretendToBeVisual: true, url: 'https://localhost/#admin/approvals' });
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
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx',
           'qh-admin-effective.jsx', 'qh-admin-access.jsx', 'qh-admin.jsx', 'qh-admin-inbox.jsx', 'qh-admin-changes.jsx');
  const calls = [];
  const st = { queue: [ROW], manualRuns: [], endpointReqs: [], autoRequests: [], grants: [], people: [], teams: [],
    killSwitch, killHistory: () => Promise.resolve([]),
    toggleKill: (on, actor, msg) => { calls.push([on, msg]); return toggle ? toggle(on, msg) : Promise.resolve({ enabled: on, cancelledCount: 2 }); },
    decide: (...a) => calls.push(['decide', ...a]), batchApprove: () => {}, approveBundle: () => {} };
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  const render = (ks) => React.act(() => root.render(React.createElement(win.AdminPanel, { st: { ...st, killSwitch: ks }, user, modeEntry: null })));
  render(killSwitch);
  const doc = win.document;
  const all = (sel) => [...doc.querySelectorAll(sel)];
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const button = (text) => all('button').find(b => b.textContent.trim() === text);
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const key = (k) => React.act(() => doc.dispatchEvent(new win.KeyboardEvent('keydown', { key: k, bubbles: true })));
  const type = (el, v) => React.act(() => {
    const set = Object.getOwnPropertyDescriptor(win.HTMLTextAreaElement.prototype, 'value').set;
    set.call(el, v);
    el.dispatchEvent(new win.Event('input', { bubbles: true }));
  });
  return { win, doc, all, click, button, flush, key, type, calls, render, unmount: () => React.act(() => root.render(null)) };
}

test('on: the queue shows the paused banner, and Resume asks once more', opts, async () => {
  const ui = mount(ON, DBA);
  const bar = ui.doc.querySelector('.qh-kill-qbar.is-paused');
  assert.ok(bar, 'a banner above the queue');
  assert.match(bar.textContent, /Queries are paused/);
  assert.match(bar.textContent, /Paused by Jordan Ray/);
  assert.match(bar.textContent, /Reason: Replica lag\./);
  ui.click(ui.button('Resume queries'));
  assert.equal(ui.calls.length, 0, 'the first click only asks');
  const row = ui.doc.querySelector('.qh-kill-qconfirm .qh-revokeconfirm');
  assert.match(row.textContent, /Resume queries\? People can submit and approve queries again on every server\./);
  assert.equal(ui.all('button').filter(b => b.textContent.trim() === 'Resume queries').length, 1,
    'one Resume button while the row asks');
  ui.click(ui.button('Keep paused'));
  assert.ok(!ui.doc.querySelector('.qh-kill-qconfirm'), 'Keep paused closes the row');
  ui.click(ui.button('Resume queries'));
  ui.click(ui.doc.querySelector('.qh-kill-qconfirm .qh-btn-primary'));
  await ui.flush();
  assert.deepEqual(ui.calls, [[false, undefined]]);
  ui.unmount();
});

test('on, below the DBA level: the banner, no button, and the sentence why', opts, () => {
  const ui = mount(ON, ADMIN);
  assert.ok(ui.doc.querySelector('.qh-kill-qbar.is-paused'));
  assert.equal(ui.all('.qh-kill-qbar button').length, 0);
  assert.match(ui.doc.querySelector('.qh-kill-qbar .qh-kill-ro').textContent, /Only a DBA or a super-admin can resume it/);
  ui.unmount();
});

test('off: a quiet line for a DBA, nothing for an admin below that level', opts, () => {
  const dba = mount(OFF, DBA);
  assert.ok(!dba.doc.querySelector('.qh-kill-qbar'), 'no banner while off');
  const line = dba.doc.querySelector('.qh-kill-qline');
  assert.match(line.textContent, /Kill switch is off\. Queries and approvals run normally\./);
  assert.equal(line.querySelector('button').textContent, 'Pause all queries…');
  dba.unmount();
  const adm = mount(OFF, ADMIN);
  assert.ok(!adm.doc.querySelector('.qh-kill-qline'));
  assert.ok(!adm.doc.querySelector('.qh-kill-qbar'));
  adm.unmount();
});

test('a missing kill state shows nothing', opts, () => {
  const ui = mount(undefined, DBA);
  assert.ok(!ui.doc.querySelector('.qh-kill-qline'));
  assert.ok(!ui.doc.querySelector('.qh-kill-qbar'));
  ui.unmount();
});

test('pause: the dialog starts with the stored reason, sends the edit, and says the count', opts, async () => {
  const ui = mount(OFF, DBA);
  ui.click(ui.button('Pause all queries…'));
  const box = ui.doc.querySelector('.qh-kill-qreason');
  assert.ok(box, 'the dialog has a reason box');
  assert.equal(box.value, 'Old incident INC-0042.', 'the box starts with the stored reason');
  assert.equal(ui.doc.querySelector('.qh-kill-qsticky').textContent,
    'If you leave this box empty, QueryHub keeps the reason that it has now.');
  ui.type(box, 'Runaway query on orders.');
  const go = ui.all('.qh-modal-foot button').find(b => b.textContent === 'Pause all queries');
  ui.click(go);
  ui.click(go);   // a second click in the same tick sends nothing more
  await ui.flush();
  assert.deepEqual(ui.calls, [[true, 'Runaway query on orders.']]);
  assert.ok(!ui.doc.querySelector('.qh-kill-qreason'), 'the dialog closes after the answer');
  ui.render({ ...ON, message: 'Runaway query on orders.' });
  assert.equal(ui.doc.querySelector('.qh-kill-qsaid').textContent,
    'QueryHub cancelled 2 running reads. Writes and schema changes continue, because a cancel can leave a change half done.');
  ui.unmount();
});

test('pause refused: the dialog stays open with the reason', opts, async () => {
  const ui = mount(OFF, DBA, () => Promise.resolve(null));
  ui.click(ui.button('Pause all queries…'));
  ui.type(ui.doc.querySelector('.qh-kill-qreason'), 'Credential leak.');
  ui.click(ui.all('.qh-modal-foot button').find(b => b.textContent === 'Pause all queries'));
  await ui.flush();
  const box = ui.doc.querySelector('.qh-kill-qreason');
  assert.ok(box, 'the dialog is still open');
  assert.equal(box.value, 'Credential leak.');
  ui.unmount();
});

test('keys row: A is listed while off and not while on', opts, () => {
  const off = mount(OFF, DBA);
  assert.match(off.doc.querySelector('.qh-adetail-keys').textContent, /A approve and run/);
  off.unmount();
  const on = mount(ON, DBA);
  const keys = on.doc.querySelector('.qh-adetail-keys').textContent;
  assert.doesNotMatch(keys, /approve and run/);
  assert.match(keys, /J next · K previous · D deny · C request changes/);
  on.key('a');
  assert.equal(on.calls.length, 0, 'A approves nothing while the switch is on');
  on.unmount();
});

test('the Kill switch screen also starts the reason box with the stored reason', opts, () => {
  const ui = mount(OFF, DBA);
  ui.click(ui.all('.qh-anav-item').find(b => b.textContent.startsWith('Kill switch')));
  assert.equal(ui.doc.querySelector('.qh-kill-msg').value, 'Old incident INC-0042.');
  ui.unmount();
});

// ---------- the mock ----------

async function mockApi() {
  const win = bareWindow();
  win.setTimeout = (fn) => { fn(); return 0; };
  win.clearTimeout = () => {};
  win.setInterval = () => 0;
  win.clearInterval = () => {};
  win.localStorage = {
    getItem: () => JSON.stringify({ handle: 'dana.kaur', role: 'super', at: 1 }),
    setItem: () => {}, removeItem: () => {},
  };
  loadInto(win, 'qh-data.jsx');
  const src = readFileSync(resolve(HERE, '..', '..', 'qh-api-mock.jsx'), 'utf8');
  const code = transformSync(src, {
    loader: 'jsx', jsx: 'transform',
    jsxFactory: 'React.createElement', jsxFragment: 'React.Fragment',
  }).code;
  new Function('window', 'with (window) {\n' + code + '\n}')(win);
  return win.qhApi;
}

test('the mock keeps the reason, as the server does', async () => {
  const api = await mockApi();
  await api.adminKillSet({ enabled: true, message: 'Replica lag.' });
  await api.adminKillSet({ enabled: false });
  assert.equal((await api.adminKillGet()).message, 'Replica lag.', 'a resume keeps the reason');
  await api.adminKillSet({ enabled: true, message: '   ' });
  assert.equal((await api.adminKillGet()).message, 'Replica lag.', 'a blank reason keeps the stored one');
  assert.equal((await api.adminKillHistory())[0].message, 'Replica lag.');
  await api.adminKillSet({ enabled: true, message: 'New incident.' });
  assert.equal((await api.adminKillGet()).message, 'New incident.');
});
