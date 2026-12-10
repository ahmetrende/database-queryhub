// Pinned results (2026-12-10): a pin keeps a finished result reachable after
// the next run of the same editor tab.
//
//   a. Pin adds a pin, a second Pin of the same result adds none
//   b. the sixth pin removes the oldest one
//   c. the workspace stores the pin fields only, never rows
//   d. a chip shows its pin, the x unpins, Results goes back to the live grid
//   e. a new live result keeps the chips (the run clears only the pin view)
//   f. a result that the server deleted says so and offers to remove the pin
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, web, jsdomOpts as opts } from './_mount.mjs';

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx'];
const W = loadInto(bareWindow(), 'qh-data.jsx');

const table = (rows, extra) => ({ kind: 'table', cols: Object.keys(rows[0]), piiCols: [], rows, total: rows.length,
  truncated: false, statement: 1, statementCount: 1,
  slice: (o, c) => rows.slice(o, o + c), fetchPage: async (o, c) => rows.slice(o, o + c), ...extra });

const pinOf = (reqId, statement, head) => W.qhPinFrom({ reqId, result: { statement }, sql: head, at: '2026-12-10T09:05:00Z' });

test('Pin adds one pin per request and statement', () => {
  const a = W.qhPinsAdd([], pinOf(101, 1, 'SELECT * FROM users'));
  assert.equal(a.added, true);
  assert.deepEqual(a.pins.map(W.qhPinKey), ['101:1']);
  const again = W.qhPinsAdd(a.pins, pinOf(101, 1, 'SELECT * FROM users'));
  assert.equal(again.added, false);
  assert.equal(again.pins.length, 1);
  // Statement 2 of the same request is a different table, so it is a new pin.
  const second = W.qhPinsAdd(a.pins, pinOf(101, 2, 'SELECT 2'));
  assert.deepEqual(second.pins.map(W.qhPinKey), ['101:1', '101:2']);
});

test('the sixth pin removes the oldest one and names it', () => {
  let pins = [];
  for (let i = 1; i <= W.QH_PIN_MAX; i += 1) pins = W.qhPinsAdd(pins, pinOf(200 + i, 1, 'SELECT ' + i)).pins;
  assert.equal(pins.length, 5);
  const out = W.qhPinsAdd(pins, pinOf(299, 1, 'SELECT last'));
  assert.equal(out.added, true);
  assert.equal(out.pins.length, 5);
  assert.equal(W.qhPinKey(out.dropped), '201:1');
  assert.deepEqual(out.pins.map(p => p.reqId), [202, 203, 204, 205, 299]);
});

test('the label has the statement, the SQL head and the time, the hover has the request id', () => {
  const p = pinOf(77, 3, 'SELECT id,\n   email   FROM accounts WHERE created_at > now()');
  const label = W.qhPinLabel(p);
  assert.match(label, /^#3 SELECT id, email FROM/);
  assert.match(label, /· \d\d:\d\d$/);
  assert.match(W.qhPinTitle(p), /Request #77 · result 3/);
  // A password literal never reaches the stored label.
  const secret = W.qhPinFrom({ reqId: 9, result: {}, sql: "ALTER ROLE app PASSWORD 'hunter2'" });
  assert.doesNotMatch(JSON.stringify(secret), /hunter2/);
});

test('the workspace stores the pin fields only, never rows', () => {
  const live = table([{ id: 1, email: 'a@example.com' }]);
  const pin = { ...pinOf(55, 1, 'SELECT email FROM users'), rows: live.rows, result: live, cols: live.cols };
  const slim = W.qhWorkspaceSlim([{ id: 't1', name: 'Q', sql: 'SELECT 1', pins: [pin], result: live }, { id: 't2', name: 'R', sql: '' }], 't1');
  const stored = slim.tabs[0].pins;
  assert.equal(stored.length, 1);
  assert.deepEqual(Object.keys(stored[0]).sort(), ['at', 'head', 'reqId', 'statement']);
  assert.doesNotMatch(JSON.stringify(slim), /a@example\.com/);
  assert.equal('pins' in slim.tabs[1], false, 'a tab without pins keeps the old record shape');
  // A reload gives the pins back. No pins and an empty list compare equal in the merge.
  assert.deepEqual(W.qhWsHydrate(slim.tabs[0]).pins.map(W.qhPinKey), ['55:1']);
  assert.equal(W.qhWsTabRow({ id: 't2', pins: [] }), W.qhWsTabRow({ id: 't2' }));
  assert.notEqual(W.qhWsTabRow(slim.tabs[0]), W.qhWsTabRow({ ...slim.tabs[0], pins: undefined }));
});

test('a pin added in another browser tab arrives through the merge', () => {
  const base = { tabs: [{ id: 't1', name: 'Q', sql: 'SELECT 1' }], activeId: 't1' };
  const mine = { tabs: [{ id: 't1', name: 'Q', sql: 'SELECT 1', result: null }], activeId: 't1' };
  const theirs = { tabs: [{ id: 't1', name: 'Q', sql: 'SELECT 1', pins: [pinOf(66, 1, 'SELECT 1')] }], activeId: 't1' };
  const m = W.qhMergeWorkspace(base, mine, theirs);
  assert.deepEqual(m.tabs[0].pins.map(W.qhPinKey), ['66:1']);
});

test('a new run clears the pin view and keeps the pins', () => {
  const app = web('qh-app.jsx');
  const run = /patch\(id, \{ status: 'pending', result: null, pinShown: null,[^}]*\}/.exec(app);
  assert.ok(run, 'the submit patch clears pinShown');
  assert.doesNotMatch(run[0], /\bpins\b/, 'the submit patch leaves pins alone');
  assert.match(app, /\{ \.\.\.x, result: res, pinShown: null \}/, 'the new result is the default view');
});

function panel(ui, props) {
  const calls = { show: [], unpin: [], pin: 0, tab: [] };
  const base = { tab: 'results', setTab: (t) => calls.tab.push(t), messages: [], audit: [], runMs: 5, onExport: () => {}, plan: null,
    onToast: () => {}, colMeta: {}, reqId: 300, unmasked: false, conn: null, onStatement: () => {}, ranOn: null, status: 'done',
    onPin: () => { calls.pin += 1; }, onPinShow: (k) => calls.show.push(k), onUnpin: (k) => calls.unpin.push(k), ...props };
  ui.render(ui.React.createElement(ui.win.ResultsPanel, base));
  return calls;
}
const cellTexts = (ui) => ui.all('td[data-cell]').map(td => td.textContent);

test('Pin, chips, the pinned view and unpin', opts, () => {
  const ui = page(FILES);
  const live = table([{ who: 'live-row' }]);
  const old = table([{ who: 'pinned-row' }]);
  const pins = [pinOf(250, 1, 'SELECT who FROM old')];

  // No pins yet: the Pin button calls onPin.
  let calls = panel(ui, { result: live, pins: [] });
  assert.equal(ui.all('.qh-res-pin').length, 0);
  ui.click(ui.doc.querySelector('.qh-res-pinbtn'));
  assert.equal(calls.pin, 1);

  // The live result is pinned: the button says so and is off.
  calls = panel(ui, { result: live, reqId: 250, pins });
  assert.equal(ui.doc.querySelector('.qh-res-pinbtn').disabled, true);
  assert.match(ui.doc.querySelector('.qh-res-pinbtn').textContent, /Pinned/);

  // A new live result (request 300): the chip stays, the live grid shows.
  calls = panel(ui, { result: live, pins });
  const chips = ui.all('.qh-res-pin');
  assert.equal(chips.length, 1);
  assert.match(chips[0].getAttribute('title'), /Request #250/);
  assert.ok(cellTexts(ui).includes('live-row'));
  ui.click(ui.doc.querySelector('.qh-res-pin-b'));
  assert.deepEqual(calls.show, ['250:1']);

  // The pin on screen: its rows, its request id, no Pin button.
  const pv = { key: '250:1', pin: pins[0], result: old, error: null, conn: null, unmasked: false };
  calls = panel(ui, { result: live, pins, pinView: pv });
  assert.ok(cellTexts(ui).includes('pinned-row'));
  assert.equal(cellTexts(ui).includes('live-row'), false);
  assert.match(ui.doc.querySelector('.qh-res-req').textContent, /#250/);
  assert.equal(ui.doc.querySelector('.qh-res-pinbtn'), null);
  assert.equal(ui.doc.querySelector('.qh-res-pin').classList.contains('is-on'), true);
  // Results again goes back to the live result. Unpin works from the bar and the chip.
  ui.click(ui.all('.qh-res-tab').find(b => /Results/.test(b.textContent)));
  assert.deepEqual(calls.show, [null]);
  ui.click(ui.doc.querySelector('.qh-res-pinbar-x'));
  ui.click(ui.doc.querySelector('.qh-res-pin-x'));
  assert.deepEqual(calls.unpin, ['250:1', '250:1']);
});

test('a pinned result that the server deleted says so and offers to remove the pin', opts, () => {
  const ui = page(FILES);
  const pins = [pinOf(250, 1, 'SELECT 1')];
  const pv = { key: '250:1', pin: pins[0], result: null, error: 'gone', conn: null, unmasked: false };
  const calls = panel(ui, { result: table([{ who: 'live-row' }]), pins, pinView: pv });
  const msg = ui.doc.querySelector('.qh-res-pinmsg.is-err');
  assert.ok(msg);
  assert.match(msg.textContent, /no longer on the server/);
  assert.equal(cellTexts(ui).includes('live-row'), false, 'the live rows do not stand in for the pin');
  ui.click([...msg.querySelectorAll('button')].find(b => /Remove the pin/.test(b.textContent)));
  assert.deepEqual(calls.unpin, ['250:1']);
  // The app maps a 404 or 410 to 'gone', other errors keep their message.
  assert.equal(W.qhPinGone({ status: 404 }), true);
  assert.equal(W.qhPinGone({ status: 410 }), true);
  assert.equal(W.qhPinGone({ status: 500 }), false);
});
