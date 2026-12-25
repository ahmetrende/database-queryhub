// Matching a typed server name on the access-request card, and the database
// choice on the request form (2026-12-06).
//
//   * One exact match is green. A disabled exact match is yellow, and Provision
//     waits until the connection is enabled.
//   * No single exact match: similar connections with cloud and score. A pick
//     saves at once (matchEndpoint), no apply button.
//   * No exact match: "Ask the requester" sends a DM with an optional message.
//   * Provision with an exact match that was not saved saves it first.
//   * The form needs a database name or "All databases", never the word "all".
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

import { loadInto } from './_load.mjs';
import { page, jsdomOpts as opts } from './_mount.mjs';

const require_ = createRequire(import.meta.url);

const BASE = { server: null, tier: 'RO', requester: 'dev.one', requestedAt: '2026-12-06T08:00:00Z', status: 'submitted' };
const EXACT_ON = { ...BASE, id: 'er_1', database: 'orders', reason: 'x',
  match: { typed: 'orders-service', saved: null, candidates: [],
    exact: { id: 7, alias: 'orders-service', host: 'orders-service.demo.example', provider: 'AWS', enabled: true, score: 1, hasDatabase: true } } };
const EXACT_OFF = { ...BASE, id: 'er_2', database: 'prefs', reason: 'x',
  match: { typed: 'prefsdb.demo-hw.example', saved: null, candidates: [],
    exact: { id: 9, alias: 'prefs-hw', host: 'prefsdb.demo-hw.example', provider: 'Huawei', enabled: false, score: 1, hasDatabase: null } } };
const SIMILAR = { ...BASE, id: 'er_3', database: 'ledger', reason: 'x',
  match: { typed: 'ledgr', saved: null, exact: null, candidates: [
    { id: 8, alias: 'ledger', host: 'ledger.demo.example', provider: 'AWS', enabled: true, score: 0.62, hasDatabase: true },
    { id: 10, alias: 'ledger-old', host: 'ledger-old.demo-hw.example', provider: 'Huawei', enabled: false, score: 0.41, hasDatabase: false }] } };
const NONE = { ...BASE, id: 'er_4', database: null, reason: 'x', match: { typed: 'payments-new', saved: null, exact: null, candidates: [] } };

function mount(reqs, extra) {
  const dom = new (require_('jsdom').JSDOM)('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  win.qhApi = {};
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx',
           'qh-admin-access.jsx', 'qh-admin-person.jsx', 'qh-admin-mask.jsx');
  const calls = { decide: [], match: [], ask: [] };
  const st = { connectionRows: [], connections: [{ name: 'orders-archive', host: 'oa.demo.example', enabled: true }],
    endpointReqs: reqs, pushToast: () => {}, accessDefaultDays: 90,
    decideEndpoint: (...a) => calls.decide.push(a),
    matchEndpoint: (...a) => { calls.match.push(a); return Promise.resolve({}); },
    askEndpoint: (...a) => { calls.ask.push(a); return Promise.resolve({}); }, ...(extra || {}) };
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  // The card is the detail of an Access row in Requests and approvals
  // (2026-12-07). One card per request, as the inbox shows the open one.
  const user = { name: 'Example Admin', role: 'super' };
  React.act(() => root.render(React.createElement('div', null,
    reqs.map(er => React.createElement(win.QhAccessRequestCard, { key: er.id, er, st, user, readOnly: false, onDecided: extra && extra.onDecided })))));
  const doc = win.document;
  const card = (i) => doc.querySelectorAll('.qh-ercard')[i || 0];
  const btn = (c, text) => [...c.querySelectorAll('button')].find(b => b.textContent.trim().startsWith(text));
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const type = (el, v) => React.act(() => {
    const proto = el.tagName === 'TEXTAREA' ? win.HTMLTextAreaElement : win.HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, v);
    el.dispatchEvent(new win.Event('input', { bubbles: true }));
  });
  return { win, doc, calls, card, btn, flush, type, click: (el) => React.act(() => { el.click(); }) };
}

test('one exact match is green, and Provision saves it before it decides', opts, async () => {
  const ui = mount([EXACT_ON]);
  const c = ui.card();
  assert.match(c.querySelector('.qh-ertarget').textContent, /^orders-service\/orders$/);
  const line = c.querySelector('.qh-ermatch-line.is-exact');
  assert.ok(line, 'green line');
  assert.match(line.textContent, /Exact match.*orders-service.*AWS/);
  assert.equal(ui.btn(c, 'Ask the requester'), undefined, 'no ask with an exact match');
  ui.click(ui.btn(c, 'Provision'));
  await ui.flush();
  assert.deepEqual(ui.calls.match, [['er_1', 7]]);
  assert.equal(ui.calls.decide.length, 1);
  assert.equal(ui.calls.decide[0][4], 7, 'the approval names the connection on the card');
});

test('the row goes away only when the server decided', opts, async () => {
  const PICKED = { ...EXACT_ON, id: 'er_6', match: { ...EXACT_ON.match, saved: EXACT_ON.match.exact } };
  for (const ok of [true, false]) {
    const gone = [];
    const ui = mount([PICKED], { decideEndpoint: () => Promise.resolve(ok), onDecided: (id) => gone.push(id) });
    ui.click(ui.btn(ui.card(), 'Provision'));
    await ui.flush();
    assert.deepEqual(gone, ok ? ['er_6'] : []);
  }
});

test('a disabled exact match is yellow and blocks Provision', opts, () => {
  const ui = mount([EXACT_OFF]);
  const c = ui.card();
  assert.ok(c.querySelector('.qh-ermatch-line.is-warn'));
  assert.match(c.textContent, /Enable it before you provision/);
  const p = ui.btn(c, 'Provision');
  assert.equal(p.disabled, true);
  assert.equal(p.title, 'Enable prefs-hw first.');
});

test('similar connections show cloud and score, and a pick saves at once', opts, async () => {
  const ui = mount([SIMILAR]);
  const c = ui.card();
  const rows = [...c.querySelectorAll('.qh-ermatch-list .qh-ermatch-row')];
  assert.equal(rows.length, 2);
  assert.match(rows[0].textContent, /ledger.*AWS.*62%/);
  assert.match(rows[1].textContent, /ledger-old.*Huawei.*disabled.*no ledger.*41%/);
  assert.equal(ui.btn(c, 'Provision').title, 'Pick the connection first.');
  ui.click(rows[0]);
  await ui.flush();
  assert.deepEqual(ui.calls.match, [['er_3', 8]]);
});

test('any connection can be picked by typing its name', opts, async () => {
  const ui = mount([SIMILAR]);
  const c = ui.card();
  ui.type(c.querySelector('.qh-ermatch-find'), 'archive');
  const row = [...ui.card().querySelectorAll('.qh-ermatch-row')].find(b => b.textContent.startsWith('orders-archive'));
  ui.click(row);
  await ui.flush();
  assert.deepEqual(ui.calls.match, [['er_3', 'orders-archive']]);
});

test('no match: the card says so and asks the requester with an optional message', opts, async () => {
  const ui = mount([NONE]);
  const c = ui.card();
  assert.match(c.querySelector('.qh-ertarget').textContent, /^payments-new\/all databases$/);
  assert.match(c.textContent, /No connection looks like this name/);
  ui.click(ui.btn(c, 'Ask the requester'));
  ui.type(ui.card().querySelector('.qh-ermatch-ask textarea'), 'Which cloud?');
  assert.match(ui.card().textContent, /The request stays open/);
  ui.click(ui.btn(ui.card(), 'Send DM'));
  await ui.flush();
  assert.deepEqual(ui.calls.ask, [['er_4', 'Which cloud?']]);
});

test('a card shows when the requester was asked', opts, () => {
  const ui = mount([{ ...NONE, askedAt: new Date(Date.now() - 5 * 60000).toISOString() }]);
  assert.match(ui.card().querySelector('.qh-ermatch-asked').textContent, /^Asked the requester 5m ago/);
  assert.ok(ui.btn(ui.card(), 'Ask again'));
});

test('a request that named a connection has no match panel', opts, () => {
  const ui = mount([{ ...BASE, id: 'er_5', server: 'prod-main', database: 'x', reason: 'r' }]);
  assert.equal(ui.card().querySelector('.qh-ermatch'), null);
  assert.equal(ui.btn(ui.card(), 'Provision').disabled, false);
});

// ---- the request form ------------------------------------------------------

function form(listed) {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx']);
  const sent = [];
  const ROWS = [{ connectionId: 'prod-main', name: 'prod-main', engine: 'postgres', env: 'production', databases: ['payments', 'ledger'], partial: false }];
  ui.render(ui.React.createElement(ui.win.RequestAccessModal, {
    onClose: () => {}, onSubmit: (r) => { sent.push(r); return Promise.resolve({ id: 'er_9' }); },
    load: () => Promise.resolve(listed ? { connections: ROWS, listed: true } : { connections: [], listed: false }) }));
  return { ...ui, sent };
}
const typeIn = (ui, el, v) => {
  const proto = el.tagName === 'TEXTAREA' ? ui.win.HTMLTextAreaElement : ui.win.HTMLInputElement;
  ui.React.act(() => { Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, v); el.dispatchEvent(new ui.win.Event('input', { bubbles: true })); });
};
const sendBtn = (ui) => ui.all('.qh-modal-foot button').find(b => /Send request/.test(b.textContent));

test('the typed form needs a database or All databases', opts, async () => {
  const ui = form(false);
  await ui.flush();
  const inputs = ui.all('.qh-modal-body input.qh-input');
  typeIn(ui, inputs[0], 'orders-service');
  typeIn(ui, ui.doc.querySelector('.qh-modal-body textarea'), 'Need a look at refunds.');
  assert.equal(sendBtn(ui).disabled, true, 'no database yet');
  typeIn(ui, inputs[1], 'all');
  assert.equal(sendBtn(ui).disabled, true, 'the word all is not a database');
  assert.match(ui.doc.querySelector('.qh-req-note-warn').textContent, /tick All databases/);
  const box = ui.doc.querySelector('.qh-req-all input');
  ui.click(box);
  assert.equal(inputs[1].disabled, true);
  assert.equal(sendBtn(ui).disabled, false);
  ui.click(sendBtn(ui));
  await ui.flush();
  assert.equal(ui.sent[0].database, null);
  assert.equal(ui.sent[0].allDatabases, true);
});

test('the picked list offers All databases as an option', opts, async () => {
  const ui = form(true);
  await ui.flush();
  ui.click(ui.all('.qh-reqrow')[0]);
  const sel = ui.doc.querySelector('.qh-modal-body select');
  assert.deepEqual([...sel.options].map(o => o.textContent), ['Select a database…', 'All databases', 'payments', 'ledger']);
});

test('the API client sends a pick by id or by alias', () => {
  const sent = [];
  const win = { fetch: async (u, o) => { sent.push([u, o && o.body]); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; } };
  const { qhApi } = loadInto(Object.assign(win, { localStorage: { getItem: () => null, setItem: () => {} }, location: { href: 'https://x/' } }), 'qh-api.jsx');
  qhApi.adminMatchEndpoint('er_3', 8);
  qhApi.adminMatchEndpoint('er_3', 'orders-archive');
  qhApi.adminAskEndpoint('er_4', '');
  assert.match(sent[0][0], /\/admin\/endpoint-requests\/3\/match$/);
  assert.equal(sent[0][1], '{"targetId":8}');
  assert.equal(sent[1][1], '{"connection":"orders-archive"}');
  assert.equal(sent[2][1], '{"message":null}');
});

test('the card shows the reason without the server and tier prefixes', opts, () => {
  const ui = mount([{ ...NONE, reason: '[server: payments-new] [requested tier: RO] New service, first look.' },
                    { ...BASE, id: 'er_6', server: 'prod-main', database: 'x', reason: 'Plain reason.' }]);
  assert.equal(ui.card(0).querySelector('.qh-ercard-reason').textContent, 'New service, first look.');
  assert.equal(ui.card(1).querySelector('.qh-ercard-reason').textContent, 'Plain reason.');
});
