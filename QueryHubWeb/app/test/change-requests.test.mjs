// Change requests of a Jr DBA (2026-12-25).
//
//   * The pages that a Jr DBA opens to ask for a change.
//   * A refused call with `askable` opens one dialog. Several calls at once
//     share one reason. The page gets an error, because nothing changed.
//   * The inbox shows the request to a super-admin, and never a person's own.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { bareWindow, loadInto } from './_load.mjs';
import { jsdomOpts, page } from './_mount.mjs';

const JR = { name: 'Selin Arda', role: 'dba', isDba: true, level: 'jr_dba' };
const DBA = { name: 'Jordan Ray', role: 'dba', isDba: true };
const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-data.jsx', 'qh-admin.jsx');

test('a Jr DBA opens the pages where a change can be asked for', () => {
  for (const id of ['grants', 'auto', 'scopes', 'teams', 'roles', 'config']) {
    assert.equal(pure.qhAdminCanOpen(id, JR), true, id);
    assert.equal(pure.qhAsksForChange(id, DBA), false, id);
  }
  for (const id of ['mask', 'ai', 'sessions', 'peoplesync']) assert.equal(pure.qhAdminCanOpen(id, JR), false, id);
  assert.equal(pure.qhAdminCanOpen('grants', DBA), false);
});

test('the inbox lists the waiting requests of other people only', () => {
  const r = (id, over) => ({ id, title: 'Give access', reason: 'Because.', status: 'pending', mine: false,
    requester: { slackId: 'U0EXAMPLE001', name: 'Selin Arda' }, createdAt: '2026-12-25T10:00:00Z', ...over });
  const rows = pure.qhInboxRows({ changeRequests: [r('1'), r('2', { mine: true }), r('3', { status: 'applied' })] });
  assert.deepEqual(rows.map(x => x.key), ['change:1']);
  assert.equal(rows[0].kindLabel, 'Change');
  assert.equal(rows[0].target, 'Give access');
});

const answer = (status, body) => ({ status, ok: status < 400, json: async () => body });
function app(respond) {
  const sent = [];
  const ui = page(['qh-modal.jsx', 'qh-api.jsx', 'qh-data.jsx', 'qh-admin-data.jsx', 'qh-admin-changes.jsx']);
  globalThis.fetch = ui.win.fetch = async (path, opts) => {
    if (String(path).endsWith('/change-requests')) { const b = JSON.parse(opts.body); sent.push(b); return respond(b); }
    return answer(403, { error: { code: 'forbidden', message: 'Refused: you need super-admin access.', askable: true } });
  };
  return { ...ui, sent, type: (v) => ui.React.act(() => {
    const el = ui.all('.qh-chg-why')[0];
    Object.getOwnPropertyDescriptor(ui.win.HTMLTextAreaElement.prototype, 'value').set.call(el, v);
    el.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
  }) };
}
const settled = (p) => p.then(() => 'done', e => e);

test('two refused calls share one dialog and one reason', jsdomOpts, async () => {
  const ui = app(() => answer(201, { request: {} }));
  ui.render(ui.React.createElement(ui.win.QhAskChangeHost, {}));
  const a = settled(ui.win.qhApi.adminDelGrant('u:U0EXAMPLE001:7'));
  const b = settled(ui.win.qhApi.adminUpdateRole(4, { maxTier: 'RW' }));
  await ui.flush(); await ui.flush();
  assert.match(ui.doc.body.textContent, /Ask for these 2 changes/);
  const send = () => ui.all('.qh-modal-foot .qh-btn-primary')[0];
  assert.equal(send().disabled, true, 'no reason yet');
  ui.type('The team moved to the replica.');
  ui.click(send());
  await ui.flush(); await ui.flush();
  const [ea, eb] = [await a, await b];
  for (const e of [ea, eb]) { assert.equal(e.asked, true); assert.equal(e.message, ui.win.QH_ASK_SENT); }
  assert.deepEqual(ui.sent.map(x => [x.method, x.path, x.reason]), [
    ['DELETE', '/admin/grants/u%3AU0EXAMPLE001%3A7', 'The team moved to the replica.'],
    ['PATCH', '/admin/roles/4', 'The team moved to the replica.']]);
  assert.deepEqual(ui.sent[1].body, { maxTier: 'RW' });
  assert.equal(ui.all('.qh-modal-foot').length, 0, 'the dialog closed');
});

test('a refused request keeps the dialog open, and Cancel sends nothing', jsdomOpts, async () => {
  const ui = app(() => answer(403, { error: { code: 'own_access', message: 'This change touches your own access.' } }));
  ui.render(ui.React.createElement(ui.win.QhAskChangeHost, {}));
  const a = settled(ui.win.qhApi.adminDelGrant('u:U0EXAMPLE001:7'));
  await ui.flush(); await ui.flush();
  ui.type('Give me more access please.');
  ui.click(ui.all('.qh-modal-foot .qh-btn-primary')[0]);
  await ui.flush(); await ui.flush();
  assert.match(ui.doc.body.textContent, /touches your own access/);
  ui.click(ui.all('.qh-modal-foot .qh-btn-ghost')[0]);
  await ui.flush();
  assert.equal((await a).code, 'change_cancelled');
});

test('with no dialog on the page the refusal stays as it is', jsdomOpts, async () => {
  const ui = app(() => answer(201, {}));
  const e = await settled(ui.win.qhApi.adminDelGrant('u:U0EXAMPLE001:7'));
  assert.equal(e.code, 'forbidden');
  assert.equal(ui.sent.length, 0);
});

test('the card shows every line and sends the decision', jsdomOpts, async () => {
  const ui = app(() => answer(201, {}));
  const calls = [];
  const st = { decideChange: (...a) => { calls.push(a); return Promise.resolve({}); } };
  const r = { id: '9', title: 'Give access', reason: 'Because of the audit.', requester: { name: 'Selin Arda' }, createdAt: new Date().toISOString(),
    lines: [{ label: 'connectionId', value: 'prod-main' }, { label: 'brandNewField', value: 'x' }] };
  ui.render(ui.React.createElement(ui.win.QhChangeCard, { r, st }));
  assert.match(ui.doc.body.textContent, /Connectionprod-main/);
  assert.match(ui.doc.body.textContent, /brandNewField/, 'an unknown field is shown, not hidden');
  ui.click(ui.all('.qh-chg-acts .qh-btn-primary')[0]);
  await ui.flush();
  assert.deepEqual(calls, [['9', true, null]]);
});

test('Escape closes only the dialog on top', jsdomOpts, async () => {
  const ui = app(() => answer(201, { request: {} }));
  const h = ui.React.createElement;
  let formClosed = 0;
  ui.render(h('div', null,
    h(ui.win.QhModal, { onClose: () => { formClosed += 1; } }, h('div', { className: 'qh-modal-title' }, 'Add person')),
    h(ui.win.QhAskChangeHost, {})));
  const call = settled(ui.win.qhApi.adminDelGrant('u:U0EXAMPLE001:7'));
  await ui.flush(); await ui.flush();
  assert.equal(ui.all('.qh-modal').length, 2);
  const esc = () => ui.React.act(() => { ui.doc.dispatchEvent(new ui.win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); });
  esc();
  await ui.flush();
  assert.equal((await call).code, 'change_cancelled');
  assert.equal(formClosed, 0, 'the form behind stays');
  esc();
  assert.equal(formClosed, 1, 'the form is on top again');
});

test('the reason dialog is drawn after every admin page', () => {
  // Overlays share one z-index, so the last one in the page is on top. Before,
  // the reason dialog was behind the Add person form and nobody could send it.
  const src = readFileSync(new URL('../../qh-admin.jsx', import.meta.url), 'utf8');
  const host = src.indexOf('<QhAskChangeHost');
  assert.ok(host > 0);
  assert.ok(host > src.lastIndexOf("{curNav === '"), 'a page is drawn after the reason dialog');
});

test('a Jr DBA decides an access request for RO only', () => {
  const jr = { role: 'dba', isDba: true, level: 'jr_dba' };
  const ui = page(['qh-admin.jsx', 'qh-admin-inbox.jsx']);
  const says = (u, tier) => ui.win.qhDecidesAccess(u, { tier });
  assert.deepEqual(['RO', 'RW', 'DDL', null].map(t => says(jr, t)), [true, false, false, false]);
  assert.deepEqual(['RO', 'DDL'].map(t => says({ role: 'super' }, t)), [true, true]);
  assert.equal(says({ role: 'dba', isDba: true }, 'RO'), false);
});
